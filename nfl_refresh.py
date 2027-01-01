"""Local NFL refresh application. Fixed actions, explicit files, no order execution."""
import argparse
import base64
import csv
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs
import uuid
import webbrowser
from zoneinfo import ZoneInfo
import nfl_excel_import as excel
import nfl_forecast_time as forecast_time
import nfl_forecast_import as source
import nfl_schedule as schedule
import nfl_comparison_board as board
import retrieve_kalshi_nfl as kalshi
from nfl_performance import Performance, GAME_PROTOCOL
from nfl_refresh_replay import RefreshPerformance
from nfl_icloud import Downloads
from nfl_inbox import classify, newest, LABELS, is_dataless, filename_kind

MAX_REQUEST=24*1024*1024


def baseline_time(value):
    return kalshi.aware(value).astimezone(ZoneInfo('America/Chicago')).strftime('%b %d, %Y %I:%M %p %Z') if value else 'unresolved'


class Workflow:
    def __init__(self,root,inbox=None,*,comparison_store=None):
        self.comparison_store = comparison_store
        self.root=Path(root).resolve();self.inbox=Path(inbox).expanduser().resolve() if inbox is not None else self.root/'Downloads/NFL';self.data=self.root/'Data/NFL'
        # A configured shared folder must already exist. Never manufacture an
        # empty substitute when iCloud or its configured location is unavailable.
        if inbox is None:self.inbox.mkdir(parents=True,exist_ok=True)
        self.data.mkdir(parents=True,exist_ok=True)
        self.downloads=Downloads()
        self.lock=threading.Lock();self.status=dict(state='inputs',message='Select an ELWAY workbook and activity export.')
        self.performance_status=dict(state='idle',message='');self.files={};self.candidate=None;self.activity=None;self.review_id=None;self.boards={}
        for path in sorted((self.data/'boards').glob('*/comparison.json')):
            if not (path.parent/'complete.json').exists():continue
            try:
                value=json.loads(path.read_text());key=f"{value['season']}-{value['week']}"
                if key not in self.boards or path.stat().st_mtime>self.boards[key].stat().st_mtime:self.boards[key]=path.parent
            except (OSError,ValueError,KeyError):continue

    def performance_config(self):
        path=self.data/'performance'
        if not (path/'activation.json').exists():
            return dict(enabled=False,state='inactive',message='Weekly model capture is not activated yet.')
        try:
            Performance(path)
            return dict(enabled=True,**self.performance_status)
        except (ValueError,OSError,KeyError) as exc:
            return dict(enabled=False,state='error',message='Weekly model capture unavailable: '+str(exc))

    def automatic_comparison_week(self,engine,season,weeks,completed=None):
        # Completion suppresses acquisition only; the service still enforces eligibility.
        if completed is None:
            self.status=dict(state='running',message='Checking retained final results for completed weeks…')
            completed=engine.completed_weeks(kalshi.utc())
        for week in range(1,19):
            if (season,week) in completed:
                continue
            self.status=dict(state='running',message=f'Choosing comparison week — Week {week}: schedule…')
            self.performance_status=dict(state='running',message=f'Checking the Week {week} comparison schedule…')
            engine.observe_results(season,week)
            self.status=dict(state='running',message=f'Choosing comparison week — Week {week}: validating saved evidence…')
            self.performance_status=dict(state='running',message=f'Validating saved evidence for the Week {week} comparison window…')
            report=engine.report(season,week,kalshi.utc())
            if report.get('protocol') == GAME_PROTOCOL:
                if report['open_games']:
                    if week not in weeks:
                        raise ValueError(f'Week {week} still has open games but is absent from the workbook')
                    return week
                if report['unresolved_games'] or not report['population']:
                    raise ValueError(f'Week {week} dates are unresolved. Select a week explicitly.')
                # Preserve the full scheduled population even when no import was made.
                engine.save_report(season, week, report['boundary'])
                continue
            if not report['cutoff']:
                raise ValueError(f'Week {week} dates are unresolved. Use Advanced options to select a week.')
            if not report['frozen']:
                if week not in weeks:
                    raise ValueError(f'Week {week} is next, but is absent from the selected workbook.')
                return week
        return None

    def capture_performance(self,raw,name,season,week,retry=False,file_time=None,engine=None):
        engine=engine if engine is not None else RefreshPerformance(self.data/'performance', schedule_cache_data=self.data)
        self.performance_status=dict(state='running',message=f'Capturing the Week {week} comparison…')
        event=engine.refresh(raw,name,season,week,retry=retry,**({'file_time':file_time} if file_time else {}))
        if event['kind']=='rejected':raise ValueError(event['payload']['error'])
        # Reimports preserve quotes; official outcomes are refreshed independently.
        if event['kind']=='duplicate':engine.observe_results(season,week)
        return engine

    def performance_summary(self,engine,season,week,expected_raw=None):
        r=engine.save_report(season,week,kalshi.utc())
        captured=sum(g['kalshi'] is not None and g['state'] in ('candidate','awaiting-outcome','scored') for g in r['games'])
        population=r.get('starting_cohort',{}).get('eligible_population',r['population'])
        missing=population-captured
        if r.get('protocol') == GAME_PROTOCOL:
            closed = population - r['open_games'] - r['unresolved_games']
            message = (f"Week {week}: {r['open_games']} open, {closed} closed, "
                       f"{r['unresolved_games']} unresolved. {captured} of {population} games "
                       f"have paired comparisons. {r['paired_games']} games scored.")
            if expected_raw is not None:
                ids = {e['id'] for e in engine.events() if e['kind'] == 'import'
                       and e['payload']['raw'] == source.digest(expected_raw)}
                selected = sum(g['selected_import'] in ids for g in r['games'])
                message += f" Requested workbook selected for {selected} games."
            self.performance_status = dict(state='attention' if missing else 'complete',
                                           message=message, week=week, report_id=r['report_id'])
            return r
        state='attention' if missing or not r['selected_import'] else 'complete'
        label='frozen' if r['frozen'] else 'saved before kickoff'
        message=(f'Week {week}: baseline {label}. {captured} of {population} games have comparison prices; '
                 f'{r["paired_games"]} results scored.') if r['selected_import'] else f'Week {week}: no qualifying baseline. The first kickoff may have passed or inputs are missing.'
        if r.get('starting_cohort'):message=r['starting_cohort']['label']+'. '+message
        if r['selection_issue']:message+=' '+r['selection_issue']
        if missing:message+=(' Missing prices remain visible; no prices will be backfilled for this week.' if r['frozen'] else ' Missing prices remain visible; retry them explicitly before the first kickoff.')
        events=engine.events()
        selected=next((e for e in events if e['id']==r['selected_import']),None)
        if selected:
            forecast=r['selected_forecast']
            basis='File creation time (publication-time proxy)' if forecast.get('time_basis') else 'Forecast published'
            message+=f'\nSelected workbook: {selected["payload"]["name"]}. {basis}: {baseline_time(forecast["updated_at"])}. Imported: {baseline_time(r["selected_imported_at"])}.'
        if expected_raw is not None:
            imports=[e for e in events if e['kind']=='import' and
                     e['payload'].get('raw')==source.digest(expected_raw) and
                     (e['payload'].get('season'),e['payload'].get('week'))==(season,week)]
            expected=engine.decode(imports[-1]) if imports else {}
            semantic=expected.get('semantic')
            if semantic and semantic==(r.get('selected_forecast') or {}).get('semantic'):
                message+='\nRequested workbook matches the selected weekly forecast.'
            else:
                state='attention'
                message+='\nRequested workbook is NOT the selected weekly forecast. The saved baseline may use an older release; inspect before kickoff. A frozen week cannot be reopened.'
        message='Weekly baseline check — '+message+f'\nWeekly cutoff: {baseline_time(r["cutoff"])}. Checked: {baseline_time(r["boundary"])}. This saved check does not establish that the vendor has no newer release.'
        self.performance_status=dict(state=state,message=message,week=week,report_id=r['report_id'])
        return r

    def scan_inputs(self):
        paths={};listing=[]
        shared='com~apple~CloudDocs' in self.inbox.parts
        folder=dict(source='icloud' if shared else 'local',available=False,
                    label='iCloud Drive / '+str(self.inbox).split('com~apple~CloudDocs/',1)[-1] if shared else 'Local NFL downloads',message='')
        try:
            # iterdir raises for a missing/unreadable directory; glob would
            # silently make that condition look like an empty, healthy inbox.
            for p in sorted(self.inbox.iterdir()):
                if p.is_symlink() or not p.is_file() or p.suffix.lower() not in ('.xlsx','.csv'):continue
                identity=source.digest(str(p).encode())
                info=p.stat()
                unavailable=is_dataless(info)
                # Do not open iCloud placeholders: even a tiny read can block on hydration.
                raw=p.read_bytes() if not unavailable and 0<info.st_size<=excel.MAX_BYTES else b''
                fingerprint=source.digest(raw) if raw else None
                input_kind,input_error=classify(p.name,raw)
                if not fingerprint:input_error='Use a nonempty file up to 8 MB.'
                if unavailable:
                    input_kind=filename_kind(p.name)
                    input_error='Not downloaded on this Mac. Check for new files.'
                after=p.stat()
                if (after.st_mtime_ns,after.st_size)!=(info.st_mtime_ns,info.st_size):raise OSError('Input changed while scanning')
                paths[identity]=p
                listing.append(dict(id=identity,name=p.name,kind=p.suffix.lower(),fingerprint=fingerprint,
                                    input_kind=input_kind,input_error=input_error,not_downloaded=unavailable,
                                    possible_kinds=['activity','pnl'] if unavailable and input_kind is None else [],
                                    modified_ns=info.st_mtime_ns,
                                    modified_at=datetime.fromtimestamp(info.st_mtime,timezone.utc).isoformat()))
            folder.update(available=True,message=f'{len(listing)} files found; {sum(bool(f["not_downloaded"]) for f in listing)} not downloaded on this Mac.' if listing else 'No Excel or CSV files here yet. Save your downloads in this folder and check again.')
        except OSError:
            paths={};listing=[]
            folder['message']='Cannot read the downloads folder. Check its location, access permissions and iCloud downloads, then check again.'
        return paths, listing, folder

    def catalog(self):
        paths, listing, folder = self.scan_inputs()
        self.files=paths
        return dict(files=listing,latest_inputs=newest(listing),inbox=str(self.inbox),input_folder=folder,status=self.status,boards=sorted(self.boards),performance=self.performance_config())

    def prepare_inputs(self,payload):
        if set(payload)-{'retry'} or not isinstance(payload.get('retry',False),bool):
            raise ValueError('Only a retry flag is accepted')
        state=self.catalog()
        folder=state['input_folder']
        if folder['source']=='icloud' and folder['available']:
            self.downloads.prepare(self.inbox,state['latest_inputs'],payload.get('retry',False))
        return state

    def automatic_inputs(self,kinds):
        state=self.catalog()
        if not state['input_folder']['available']:raise ValueError(state['input_folder']['message'])
        selected={kind:state['latest_inputs'][kind] for kind in kinds}
        for kind,item in selected.items():
            if item['state']!='ready':raise ValueError(LABELS[kind]+': '+item['message'])
        specs={kind:{key:item[key] for key in ('id','fingerprint')} for kind,item in selected.items()}
        return specs,selected

    def generate_latest(self,payload):
        if set(payload)-{'performance_week','retry_missing'}:raise ValueError('Automatic refresh accepts only comparison options')
        try:
            specs,selected=self.automatic_inputs(('forecast','activity'))
        except (ValueError,OSError) as exc:
            if self.performance_config().get('enabled'):
                self.performance_status=dict(state='attention',message='Weekly baseline check unconfirmed: '+str(exc)+'. Latest inputs could not be confirmed. Any previous baseline remains unchanged.')
                self.status=dict(state='attention',message=str(exc)+'. Previous sheets remain available.')
            raise
        return self.generate(dict(payload,**specs),automatic_inputs=selected)

    def accounting_latest(self,payload):
        if payload:raise ValueError('Automatic accounting takes no file or path parameters')
        specs,selected=self.automatic_inputs(('activity','pnl'))
        result=self.update_accounting(specs)
        return dict(result,used_inputs=selected)

    def file_bytes(self,spec,kind,with_time=False):
        if not isinstance(spec,dict) or set(spec) not in ({'id'},{'id','fingerprint'}):raise ValueError('Select a file from the NFL inbox')
        path=self.files.get(spec['id'])
        if not path or path.is_symlink() or path.resolve().parent!=self.inbox or path.suffix.lower()!=kind:raise ValueError('Selected inbox file is unavailable')
        info=path.stat()
        if is_dataless(info):raise ValueError('Selected file is not downloaded on this Mac. Check for new files.')
        if not 0<info.st_size<=excel.MAX_BYTES:raise ValueError('Use a nonempty file up to 8 MB')
        if with_time:
            raw,file_time=forecast_time.read_file(path)
            if 'fingerprint' in spec and source.digest(raw)!=spec['fingerprint']:raise ValueError('Selected file changed; select it again before refreshing')
            return raw,path.name,file_time
        raw=path.read_bytes()
        if 'fingerprint' in spec and source.digest(raw)!=spec['fingerprint']:raise ValueError('Selected file changed; select it again before refreshing')
        return raw,path.name

    def generate(self,payload,automatic_inputs=None):
        if not self.lock.acquire(False):raise ValueError('A generation is already running')
        config={}
        try:
            config=self.performance_config()
            from elway_admission import Admission, workbook_is_current
            forecast = payload.get('forecast')
            if not isinstance(forecast, Admission):
                raw,name,file_time=self.file_bytes(forecast,'.xlsx',with_time=True)
            activity,activity_name=self.file_bytes(payload.get('activity'),'.csv')
            target=payload.get('performance_week','auto' if config['enabled'] else None);retry=payload.get('retry_missing',False)
            if type(retry) is not bool:raise ValueError('Invalid retry selection')
            if config['enabled']:
                if target!='auto' and (type(target) is not int or not 1<=target<=18):raise ValueError('Select the week for the model comparison')
            elif target is not None or retry:
                raise ValueError(config['message'])
            attempt=self.data/'refreshes'/uuid.uuid4().hex
            provenance = {}
            if isinstance(forecast, Admission):
                if not config['enabled'] or not automatic_inputs or target != 'auto' or retry:
                    raise ValueError('ELWAY admission requires automatic performance selection')
                raw, name, proof = forecast.prepare(self, attempt, activity)
                file_time = None
                provenance = dict(elway_receipt=proof, automatic_inputs=automatic_inputs,
                                  selection_rule=proof['rule'])
            elif automatic_inputs:
                if not workbook_is_current(self.data, raw):
                    raise ValueError('Inbox workbook is not newer than the admitted ELWAY release. Use explicit selection for manual recovery.')
                provenance = dict(automatic_inputs=automatic_inputs, selection_rule='latest-local-modification-time-v1')
            source.write_once(attempt/'started.json', source.encode(dict(
                at=kalshi.utc(), forecast_sha256=source.digest(raw), activity_sha256=source.digest(activity),
                scope='all workbook weeks', **provenance)))
            self.status=dict(state='running',message='Checking the selected files…')
            threading.Thread(target=self.run,args=(raw,name,activity,attempt,target,retry,file_time),daemon=True).start()
            return self.status
        except Exception as exc:
            if config.get('enabled'):
                self.performance_status=dict(state='attention',message='Weekly baseline check failed: '+str(exc)+'. This request did not confirm the requested workbook and comparison prices. Any previous baseline remains unchanged; resolve the issue before kickoff.')
                self.status=dict(state='attention',message=str(exc)+'. Previous sheets remain available.')
            self.lock.release()
            raise

    def update_accounting(self, payload):
        """Local two-file accounting import; never calls schedule or price providers."""
        if not self.lock.acquire(False):raise ValueError('An update is already running')
        try:
            from nfl_accounting import save
            activity, _ = self.file_bytes(payload.get('activity'), '.csv')
            pnl, _ = self.file_bytes(payload.get('pnl'), '.csv')
            from nfl_accounting import load, review_items
            at = kalshi.utc()
            save(self.data, activity, pnl, at)
            coverage = {}
            lots, issues = load(self.data, None, at, coverage=coverage)
            review = review_items(issues, coverage)
            duplicates = any(i['reason'] == 'Duplicate activity trades' for i in review)
            self.status = dict(state='attention' if review else 'complete', updated=True,
                message=f"Accounting imported. {len(lots)} closed NFL lots across saved exports. " +
                (f"{len(review)} accounting issues need review. " if review else '') +
                ("Duplicate trades detected. " if duplicates else '') +
                (f"{len(issues)-len(review)} markets have trades without confirmed closes. " if len(issues)>len(review) else '') +
                'See the season table for game matching and coverage. Prices were not refreshed.')
            return self.status
        finally:self.lock.release()

    def run(self,raw,name,activity,attempt,performance_week=None,retry_missing=False,file_time=None):
        try:
            candidate=excel.prepare(raw,name,self.data/'forecasts',file_time) if file_time else excel.prepare(raw,name,self.data/'forecasts')
            from nfl_activity import REQUIRED
            reader=csv.DictReader(io.StringIO(activity.decode('utf-8-sig')))
            if not REQUIRED.issubset(reader.fieldnames or []):raise ValueError('Activity export missing required columns')
            for row in reader:
                if row.get('Market_Ticker','').startswith('KXNFLGAME-') and row.get('type') in ('Trade','Settlement'):
                    if kalshi.aware(row['Original_Date'])>kalshi.aware(kalshi.utc()):raise ValueError('Activity has a future timestamp')
            if any(r['conditional'] for r in candidate['rows']):raise ValueError('Workbook contains marked conditional projections; use the main forecast table')
            verified={week:excel.validate_automatically(candidate,week,self.data/'forecasts') for week in candidate['weeks']}
            activity_path=self.data/'activity'/source.digest(activity)/'activity.csv';source.write_once(activity_path,activity)
            source.write_once(activity_path.parent/('import-'+uuid.uuid4().hex+'.json'),source.encode(dict(imported_at=kalshi.utc(),source_sha256=source.digest(activity))))
            self.candidate=candidate;self.activity=activity_path
            season=candidate['season'];failures=[];completed=[];pending_dates=[]
            engine=None;performance_errors=[];completed_research=frozenset()
            if performance_week is not None:
                try:
                    engine=RefreshPerformance(self.data/'performance', schedule_cache_data=self.data)
                    self.status=dict(state='running',message='Checking retained final results for completed weeks…')
                    completed_research=engine.completed_weeks(kalshi.utc())
                    if performance_week=='auto':
                        performance_week=self.automatic_comparison_week(engine,season,candidate['weeks'],completed=completed_research)
                    if performance_week is not None:
                        if performance_week not in candidate['weeks']:raise ValueError('Selected week is absent from the workbook')
                        engine=self.capture_performance(raw,name,season,performance_week,retry_missing,engine=engine,**({'file_time':candidate['file_time']} if candidate.get('file_time') else {}))
                    else:
                        self.performance_status=dict(state='complete',message='Model comparison: season capture windows closed. Saved results continue to update.')
                except Exception as exc:
                    performance_errors.append(str(exc))
                    self.performance_status=dict(state='attention',message='Weekly comparison: '+str(exc))
            enrolled=set()
            if engine:
                enrolled={(e['payload']['season'],e['payload']['week']) for e in engine.events() if e['kind']=='import'}
            discovery = {}  # This workbook only, never research captures.
            for index,week in enumerate(candidate['weeks'],1):
                try:
                    self.status=dict(state='running',message=f'Refreshing week {week} ({index} of {len(verified)}): schedule…')
                    sf,s=schedule.capture(self.data/'schedules',season,week)
                    if engine and (season,week) in enrolled:
                        try:engine.record_schedule_capture(sf,season,week)
                        except Exception as exc:performance_errors.append(f'Week {week} result update: {exc}')
                    if s['error']:raise ValueError(s['error'])
                    dates=[kalshi.aware(g['kickoff']).astimezone(board.NY).date().isoformat() for g in s['rows'] if g['kickoff']]
                    if not dates:
                        pending_dates.append(dict(week=week,schedule=str(sf),games=len(s['rows'])))
                        continue
                    self.status=dict(state='running',message=f'Refreshing week {week} ({index} of {len(verified)}): prices…')
                    kf,k=kalshi.capture(self.data/'kalshi',min(dates),max(dates),discovery=discovery)
                    if k['state']!='complete':raise ValueError('Kalshi capture incomplete')
                    folder,data=board.build(self.data/'boards',verified[week],self.data/'forecasts',sf,kf,activity_path)
                    board.replay(folder)
                    self.boards[f'{season}-{week}']=folder;completed.append(dict(week=week,board=folder.name))
                except Exception as exc:failures.append(dict(week=week,error=str(exc)))
            if engine:
                try:
                    # Refresh previously enrolled weeks even with a one-week workbook.
                    for old_season,old_week in sorted(enrolled):
                        self.status=dict(state='running',message=f'Validating saved evidence and updating Week {old_week} performance results…')
                        if ((old_season, old_week) not in completed_research
                                and (old_season != season or old_week not in candidate['weeks'])):
                            engine.observe_results(old_season,old_week)
                        engine.save_report(old_season,old_week,kalshi.utc())
                    if type(performance_week) is int:
                        self.status=dict(state='running',message=f'Finalizing Week {performance_week} performance summary…')
                        self.performance_summary(engine,season,performance_week,expected_raw=raw)
                except Exception as exc:performance_errors.append(str(exc))
            if performance_errors:
                self.performance_status=dict(state='attention',message='Weekly comparison: '+'; '.join(performance_errors))
            result=dict(at=kalshi.utc(),completed=completed,failures=failures,pending_dates=pending_dates,
                        performance=self.performance_status,performance_errors=performance_errors)
            source.write_once(attempt/('complete.json' if not failures else 'partial.json'),source.encode(result))
            if failures:
                self.status=dict(state='attention',message=f"Updated {len(completed)} of {len(verified)} weeks. Needs attention: "+'; '.join(f"Week {x['week']}: {x['error']}" for x in failures)+'. Older captures remain labeled with their original times.',updated=bool(completed))
            else:
                note=(' '+', '.join(f"Week {x['week']}" for x in pending_dates)+': date/time TBD. Games remain listed in their weeks.') if pending_dates else ''
                self.status=dict(state='complete',message=f"Bet Sheet refreshed: {candidate['game_count']} games. {len(completed)} weeks updated."+note,updated=True)
            if candidate.get('file_time'):
                self.status['message']+=' '+forecast_time.LABEL+'. Publisher update time is unknown.'
        except Exception as exc:
            self.status=dict(state='attention',message=str(exc)+'. Previous sheets remain available.')
            if performance_week is not None:
                self.performance_status=dict(state='attention',message='Weekly baseline check failed: '+str(exc)+'. This refresh did not confirm the requested workbook and comparison prices. Any previous baseline remains unchanged; resolve the issue before kickoff.')
            source.write_once(attempt/'failed.json',source.encode(dict(at=kalshi.utc(),error=str(exc))))
        finally:self.lock.release()


def handler(workflow,token,mlb_reports=None,mlb_update_config=None,*,nfl_reader=None):
    from performance_reader import NFLReader, MLBReader, DEFAULT_MLB, navigation, NAV_CSS, READER_ERRORS
    if nfl_reader is None and workflow is not None:
        nfl_reader = NFLReader(workflow.root/'Data/NFL/performance')
    mlb_reader = MLBReader(mlb_reports if mlb_reports is not None else DEFAULT_MLB)
    from mlb_performance_update import UpdateController
    updates = UpdateController(mlb_reader.root,mlb_update_config)
    from mlb_odds_store import OddsStore
    mlb = OddsStore(workflow.root/'Data/MLB/odds') if workflow is not None else None
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def send(self,status,data,kind='application/json'):
            body=source.encode(data) if kind=='application/json' else data
            self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Referrer-Policy','no-referrer')
            if self.path.startswith('/performance/mlb/saved/'):
                self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; sandbox allow-same-origin allow-downloads; frame-ancestors 'self'")
            self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'; object-src 'none'; base-uri 'none'")
            self.end_headers();self.wfile.write(body)
        def trusted(self,write=False):
            origin=f'http://127.0.0.1:{self.server.server_port}'
            if self.headers.get('Host')!=f'127.0.0.1:{self.server.server_port}':return False
            if self.headers.get('Sec-Fetch-Site')=='cross-site':return False
            if write:return self.headers.get('Origin')==origin and secrets.compare_digest(self.headers.get('X-Pops-Token',''),token) and self.headers.get('Content-Type')=='application/json'
            return True
        def do_GET(self):
            if not self.trusted():return self.send(403,dict(error='Local access only'))
            path=urlsplit(self.path).path
            try:
                if path=='/strategy/nfl':
                    from nfl_strategy import render
                    html = render(workflow.data, workflow.comparison_store)
                    return self.send(200, html, 'text/html; charset=utf-8')
                if path=='/wagers/nfl':
                    from nfl_wagers import render
                    query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    html = render(workflow.data, query, latest=newest(workflow.scan_inputs()[1]),
                                  additional_schedule_root=workflow.comparison_store)
                    return self.send(200, html, 'text/html; charset=utf-8')
                if path=='/performance/nfl':
                    return self.send(200,nfl_reader.render(parse_qs(urlsplit(self.path).query,keep_blank_values=True)),'text/html; charset=utf-8')
                if path=='/navigation-state.js':
                    return self.send(200,Path(__file__).with_name('navigation_state.js').read_bytes(),'text/javascript; charset=utf-8')
                if path=='/performance/mlb':
                    return self.send(200,mlb_reader.render(parse_qs(urlsplit(self.path).query,keep_blank_values=True),updates=updates,token=token),'text/html; charset=utf-8')
                if path=='/api/mlb/performance/update':return self.send(200,updates.status())
                m=re.fullmatch(r'/performance/mlb/update/evidence/([0-9a-f]{32})/collection.json',path)
                if m:return self.send(200,updates.download(m[1]),'application/octet-stream')
                m=re.fullmatch(r'/performance/nfl/report/([0-9a-f]{64})\.json',path)
                if m:return self.send(200,nfl_reader.download(m[1]),'application/octet-stream')
                if path.startswith('/performance/mlb/saved/'):
                    try:
                        raw,kind=mlb_reader.asset(path.removeprefix('/performance/mlb/saved/'))
                        return self.send(200,raw,kind)
                    except READER_ERRORS:
                        return self.send(404,b'<h1>Saved report unavailable</h1><p>The selected saved report or evidence is missing or invalid. No substitute was selected and no update was attempted.</p>','text/html; charset=utf-8')
                if path=='/mlb':
                    from nfl_brand import BRAND_CSS, BRAND_MARK
                    html=Path(__file__).with_name('mlb_odds.html').read_text().replace('__BRAND_CSS__',BRAND_CSS).replace('__BRAND_MARK__',BRAND_MARK).replace('__TOKEN__',token).replace('__PRODUCT_NAV__',navigation('mlb','bet')).replace('__NAV_CSS__',NAV_CSS)
                    return self.send(200,html.encode(),'text/html; charset=utf-8')
                if path=='/api/mlb/day':
                    from mlb_odds import aware, CENTRAL
                    query=parse_qs(urlsplit(self.path).query,keep_blank_values=True)
                    if set(query)-{'date'} or any(len(v)!=1 for v in query.values()):raise ValueError('Select one date')
                    day=query.get('date',[aware(mlb.clock()).astimezone(CENTRAL).date().isoformat()])[0]
                    return self.send(200,mlb.read(day))
                m=re.fullmatch(r'/mlb/evidence/(\d{4}-\d{2}-\d{2})/([0-9a-f]{32})/(complete\.json|result\.json|started\.json|request-\d{3}\.json|raw/\d{3}\.body)',path)
                if m:return self.send(200,mlb.download(*m.groups()),'application/octet-stream')
                if path=='/':
                    from nfl_brand import BRAND_CSS, BRAND_MARK
                    html=(Path(__file__).with_name('nfl_refresh.html')).read_text().replace('__BRAND_CSS__',BRAND_CSS).replace('__BRAND_MARK__',BRAND_MARK).replace('__TOKEN__',token).replace('__VERSION__',Path(__file__).with_name('VERSION').read_text().strip()).replace('__PRODUCT_NAV__',navigation('nfl','bet')).replace('__NAV_CSS__',NAV_CSS)
                    return self.send(200,html.encode(),'text/html; charset=utf-8')
                if path=='/season':
                    from nfl_season_board import assemble,render
                    season = assemble(workflow.data, list(workflow.boards.values()), workflow.candidate,
                                      additional_schedule_root=workflow.comparison_store)
                    html=render(season).replace('</body>','<script src="/navigation-state.js"></script></body>')
                    return self.send(200,html.encode(),'text/html; charset=utf-8')
                if path=='/api/state':return self.send(200,workflow.catalog())
                m=re.fullmatch(r'/board/(board-[a-f0-9]{32}|activity-[a-f0-9]{32})/(board.html|comparison.json|complete.json)',path)
                if m:
                    folder=workflow.data/'boards'/m[1]
                    if folder.is_symlink() or folder not in workflow.boards.values():raise ValueError('Board unavailable')
                    target=folder/m[2]
                    if target.is_symlink():raise ValueError('Invalid saved board')
                    board.replay(folder,check_html=False)
                    if m[2]=='board.html':
                        from nfl_board_view import render
                        return self.send(200,render(json.loads((folder/'comparison.json').read_text())).encode(),'text/html; charset=utf-8')
                    return self.send(200,target.read_bytes(),'application/octet-stream')
                if path=='/api/boards':return self.send(200,{k:v.name for k,v in workflow.boards.items()})
                return self.send(404,dict(error='Not found'))
            except (ValueError,OSError,KeyError) as exc:return self.send(400,dict(error=str(exc)))
        def do_POST(self):
            if not self.trusted(True):return self.send(403,dict(error='Refresh request must come from this local app'))
            try:
                self.connection.settimeout(15)
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=MAX_REQUEST:raise ValueError('Request exceeds limit')
                payload=json.loads(self.rfile.read(length))
                if not isinstance(payload,dict):raise ValueError('Invalid request')
                if self.path=='/api/mlb/performance/update':
                    if payload:raise ValueError('Report update takes no filter or path parameters')
                    return self.send(202,updates.start())
                if self.path=='/api/mlb/refresh':
                    if set(payload)!={'date'}:raise ValueError('Refresh requires only the selected date')
                    return self.send(200,mlb.start(payload['date']))
                if self.path=='/api/prepare-inputs':return self.send(200,workflow.prepare_inputs(payload))
                if self.path=='/api/generate':return self.send(200,workflow.generate(payload))
                if self.path=='/api/accounting':return self.send(200,workflow.update_accounting(payload))
                if self.path=='/api/generate-latest':return self.send(200,workflow.generate_latest(payload))
                if self.path=='/api/accounting-latest':return self.send(200,workflow.accounting_latest(payload))
                return self.send(404,dict(error='Unknown action'))
            except Exception as exc:return self.send(400,dict(error=str(exc)))
    return Handler


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=Path.home()/'PopsEdge');p.add_argument('--inbox',type=Path,help='Existing NFL input folder, including an iCloud Drive folder; data archives remain under --root');p.add_argument('--port',type=int,default=8766);p.add_argument('--no-browser',action='store_true');p.add_argument('--mlb-reports',type=Path,help='Existing saved MLB reporting output root');p.add_argument('--mlb-update-config',type=Path,help='Trusted local configuration for explicit report updates')
    p.add_argument('--comparison-store', type=Path, help='Optional second store for saved NFL schedule observations')
    args=p.parse_args()
    workflow=Workflow(args.root,args.inbox,comparison_store=args.comparison_store);server=ThreadingHTTPServer(('127.0.0.1',args.port),handler(workflow,secrets.token_hex(32),args.mlb_reports,args.mlb_update_config))
    url=f'http://127.0.0.1:{server.server_port}/';print('NFL Bet Sheet: '+url,flush=True)
    if not args.no_browser:webbrowser.open(url)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()

if __name__=='__main__':main()
