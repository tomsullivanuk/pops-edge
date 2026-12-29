"""Saved predictions and explicitly requested comparison-only public captures."""
import fcntl
import json
import threading
import uuid
from pathlib import Path
import re
from datetime import datetime, timezone
import nfl_forecast_import as source
import nfl_excel_import as excel
import nfl_schedule as schedule
import retrieve_kalshi_nfl as kalshi
import nfl_comparison_board as board
from nfl_season_board import season_candidate
from performance_reader import safe_path

COMPARE_JS='''<script>
const compareButton=document.getElementById('compareOnly'),compareStatus=document.getElementById('compareStatus');
async function comparePoll(){try{const r=await fetch('/api/nfl/comparisons/status'),s=await r.json();compareStatus.textContent=(s.week?'Week '+s.week+': ':'')+s.message;compareButton.disabled=s.state==='running'||running;if(s.state==='running')setTimeout(comparePoll,1500);}catch(e){compareStatus.textContent=e.message;}}
compareButton.addEventListener('click',async()=>{compareButton.disabled=true;try{await api('/api/nfl/comparisons/refresh',{week:Number(document.getElementById('compareWeek').value)});comparePoll();}catch(e){compareStatus.textContent=e.message;compareButton.disabled=false;}});comparePoll();
</script>'''
COMPARE_HTML='''<details style="margin-top:16px"><summary>Comparison prices only</summary><p>This separate action refreshes public prices for one week without importing files or updating Performance reports. Return to Bet Sheet and reload to see the new capture.</p><label>Week <select id="compareWeek">'''+''.join(f'<option value="{n}">Week {n}</option>' for n in range(1,19))+'''</select></label><button id="compareOnly">Refresh comparison prices only</button><p id="compareStatus" role="status"></p></details>'''


def folders(data, store=None):
    chosen={}
    for root in ([data,store] if store is not None else [data]):
        if root == store:
            paths=[]
            for outcome in (store/'attempts').glob('*/complete.json'):
                result=json.loads(safe_path(store,str(outcome.relative_to(store))).read_bytes())
                name=result.get('board','')
                if result.get('state')!='complete' or not re.fullmatch('board-[0-9a-f]{32}',name):raise ValueError('Invalid saved comparison selection')
                paths.append(store/'boards'/name/'comparison.json')
        else:
            paths=(root/'boards').glob('*/comparison.json')
        for p in paths:
            safe_path(root,str(p.relative_to(root)))
            if not safe_path(root, (p.parent/'complete.json').relative_to(root)).exists():
                if root == store:
                    raise ValueError('Incomplete comparison selected')
                continue
            v=json.loads(p.read_bytes());key=(v['season'],v['week'])
            at=source.timestamp(v['generated_at'])
            if at>datetime.now(timezone.utc):raise ValueError('Saved comparison is in the future')
            if key not in chosen or at>chosen[key][0]:chosen[key]=(at,p.parent)
            elif at==chosen[key][0] and p.parent!=chosen[key][1]:
                # Identical comparison moments can include later activity-only overlays.
                # Prefer original board over activity overlay; price evidence is unchanged.
                previous=chosen[key][1]
                if p.parent.name.startswith('board-') and previous.name.startswith('activity-'):chosen[key]=(at,p.parent)
                elif p.parent.name.startswith('board-')==previous.name.startswith('board-') and p.read_bytes()!=(previous/'comparison.json').read_bytes():raise ValueError('Ambiguous saved comparison')
    return [value[1] for _,value in sorted(chosen.items())]


class Predictions:
    def __init__(self, data, store):
        self.data=Path(data);self.store=Path(store);self.guard=threading.Lock()
        self.state={'state':'idle','message':'Choose a week to refresh its public comparison prices.'}
        attempts=list((self.store/'attempts').glob('*/started.json'))
        if attempts:
            latest=max(attempts,key=lambda p:source.timestamp(json.loads(safe_path(self.store,p.relative_to(self.store)).read_bytes())['started_at'])).parent
            for name in ('complete.json','failed.json'):
                if (latest/name).exists():
                    self.state=json.loads(safe_path(self.store,(latest/name).relative_to(self.store)).read_bytes())
                    if (not isinstance(self.state, dict) or self.state.get('state') != name.split('.')[0]
                            or self.state.get('attempt') != latest.name):
                        self.state = dict(state='failed', message='Invalid saved comparison result')
                    break
            else:
                self.state={'state':'interrupted','message':'Previous comparison refresh did not finish. Earlier saved comparisons are retained; retry explicitly.'}

    def status(self):
        return dict(self.state)

    def start(self,payload):
        if not isinstance(payload,dict) or set(payload)!={'week'} or type(payload['week']) is not int or not 1<=payload['week']<=18:
            raise ValueError('Select one NFL week (1–18). No paths or other parameters are accepted.')
        if not self.guard.acquire(False):raise ValueError('A comparison refresh is already running')
        lock=None
        try:
            c=season_candidate(self.data, source.now());week=payload['week']
            if week not in c['weeks']:raise ValueError('Selected week is absent from the saved workbook')
            if any(r['conditional'] for r in c['rows'] if r['week']==week):raise ValueError('Conditional forecasts require review')
            lock=safe_path(self.store,'refresh.lock').open('a+b')
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            attempt=self.store/'attempts'/uuid.uuid4().hex
            source.write_once(attempt/'started.json',source.encode({'started_at':source.now(),'week':week,'forecast_source':c['source'],'scope':'public comparison only; no Performance update'}))
            self.state={'state':'running','week':week,'message':'Reading the public NFL schedule…','attempt':attempt.name}
            threading.Thread(target=self.run,args=(c,week,attempt,lock),daemon=True).start()
            return self.status()
        except Exception:
            if lock is not None:lock.close()
            self.guard.release();raise

    def run(self,c,week,attempt,lock):
        result=None
        try:
            # Copy only the selected immutable workbook receipt/bytes into the new comparison store.
            ident=c['source']['source_sha256']
            old=self.data/'forecasts/sources'/ident;new=self.store/'forecasts/sources'/ident
            for name in ('source.xlsx','receipt.json','file-time.json'):
                if (old/name).exists():source.write_once(safe_path(self.store,(new/name).relative_to(self.store)),safe_path(self.data,str((old/name).relative_to(self.data))).read_bytes())
            verified=excel.validate_automatically(c,week,self.store/'forecasts')
            sf,s=schedule.capture(self.store/'schedules',c['season'],week)
            if s['error']:raise ValueError('NFL schedule unavailable: '+s['error'])
            now=datetime.now(timezone.utc)
            upcoming=[g for g in s['rows'] if g['kickoff'] and kalshi.aware(g['kickoff'])>now]
            if not upcoming:raise ValueError('No future dated games in this week; no market requests made. Saved forecasts remain available.')
            dates=[kalshi.aware(g['kickoff']).astimezone(board.NY).date().isoformat() for g in upcoming]
            self.state={**self.state,'message':'Capturing public Kalshi offers for the selected week…'}
            kf,k=kalshi.capture(self.store/'kalshi',min(dates),max(dates))
            if k['state']!='complete':raise ValueError('Kalshi capture incomplete: '+str(k.get('issue','Inspect saved capture')))
            folder,v=board.build(self.store/'boards',verified,self.store/'forecasts',sf,kf)
            board.replay(folder)
            result={'state':'complete','week':week,'message':'Comparison capture complete. Refreshing the page rechecks price age; quotes expire after five minutes.','attempt':attempt.name,'board':folder.name,'forecast_updated_at':c['updated_at'],'prices_captured_at':v['capture_completed_at'],'completed_at':source.now(),'ranked_games_at_capture':v['ranked_games']}
        except Exception as exc:
            result={'state':'failed','week':week,'message':str(exc)+'. Previous saved comparisons retain their original timestamps.','attempt':attempt.name,'completed_at':source.now()}
        finally:
            try:
                source.write_once(attempt/('complete.json' if result['state']=='complete' else 'failed.json'),source.encode(result))
                self.state=result
            except Exception as exc:
                self.state={'state':'failed','message':'Could not save refresh outcome: '+str(exc)}
            lock.close();self.guard.release()
