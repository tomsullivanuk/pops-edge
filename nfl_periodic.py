"""2026 season. Only official schedules may enter NFL Performance."""
import fcntl, json, math, os, time, uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
import kalshi_client
import nfl_postseason as post
import nfl_schedule as schedule
import nfl_completion as completion
import nfl_comparison_board as board
import retrieve_kalshi_nfl as k
from nfl_refresh_replay import RefreshPerformance

CT=ZoneInfo('America/Chicago')
YEAR=2026
END=datetime(2027,2,22,tzinfo=CT)
REG_END=datetime(2027,1,20,tzinfo=CT)
def read(path):
    return json.loads(path.read_bytes())
def write(path,value):
    with path.open('xb') as f:
        f.write(k.encode(value))
def update(path,value):
    tmp=path.with_suffix('.'+uuid.uuid4().hex)
    write(tmp,value)
    tmp.replace(path)

def cadence(seconds):
    for limit,minutes in [(0,0),(10800,5),(86400,15),(259200,30),(604800,60)]:
        if seconds<=limit:return minutes
    return 360

def slot(g,at):
    if not g.get('kickoff') or g['status']!='SCHEDULED' or g['phase'] not in (None,'PREGAME') or g['final']:return None
    left=(k.aware(g['kickoff'])-at).total_seconds()
    minutes=cadence(left)
    if not minutes:return None
    return [g['kickoff'],minutes,math.ceil(left/(60*minutes))]

def daily(at):
    local=at.astimezone(CT)
    return (local.date()-timedelta(days=int(local.hour<6))).isoformat()

def schedule_due(record,now):
    if not record:return 'schedule'
    last=k.aware(record['at'])
    if last>now:raise ValueError('Future schedule')
    games=record['games']
    future=False
    for g in games:
        if not g['kickoff']:
            future=True
            continue
        start=k.aware(g['kickoff'])
        age=(now-start).total_seconds()
        if age>=0 and age<8*86400 and daily(now)!=daily(last):return 'correction'
        if g['final']:continue
        if age>=9000 and age<7*86400:
            if int((age-9000)//900)>int(((last-start).total_seconds()-9000)//900):return 'results'
        if age<9000:
            future=True
            if start.astimezone(CT).date()==now.astimezone(CT).date() and int(last.timestamp()/3600)!=int(now.timestamp()/3600):return 'schedule'
    if future and (now-last).total_seconds()>=43200:return 'schedule'
    return None

def extract(folder,week):
    s=schedule.replay(folder)
    raw=(folder/'source.html').read_bytes()
    outcomes=completion.summaries(raw,YEAR,week)
    if not s['rows']:raise ValueError('Empty official week')
    games=[]
    for row in s['rows']:
        result=outcomes[row['game_id']]
        games.append(dict(row,week=week,final=result['state']=='final',phase=result.get('phase'),
                          result=result))
    return dict(games=games,at=s['completed_at'],source=folder.name,digest=s['raw_sha256'])

def identity(g):
    return frozenset((g['home'],g['away'])),k.aware(g['kickoff']).astimezone(board.NY).date().isoformat()

class Tick:
    def __init__(self,data,clock,nfl,kalshi,pause=time.sleep,weeks=None,*,recovery=None):
        self.recovery=recovery
        self.include_post=weeks is None
        if weeks is None:weeks=(15,16,17,18)
        self.data,self.clock,self.nfl,self.kalshi,self.pause,self.weeks=data,clock,nfl,kalshi,pause,weeks
        self.root=data/'periodic-v1'
        self.path=self.root/'state.json'
        self.at=k.aware(clock())
        self.run=self.root/'runs'/(self.at.strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex)
        self.report=dict(start=self.at.isoformat(),issues=[],calls=[],prices={},schedules={},closed={},changed=[])
        self.throttled=False
        self.retry_budget=3

    def issue(self,source,error):
        self.report['issues'].append([source,str(error)[:180]])

    def request(self,kind,fetch,args,deadline=None,priority_at=None):
        recovery=self.recovery
        if self.throttled and kind in ('discovery','prices'):raise ValueError('Kalshi rate limit')
        ticket=None
        for attempt in range(2):
            error=None
            if kind=='prices':self.pause(.15)
            start=self.clock()
            if k.aware(start)<self.at or (deadline and k.aware(start)>=deadline):raise ValueError('Outside pregame window')
            i=len(self.report['calls'])
            name=f'call-{i:03d}'
            meta=dict(kind=kind,request=args,started=start,retry=bool(attempt))
            write(self.run/(name+'.start'),meta)
            try:
                with kalshi_client.observation(self.run.name,deadline.timestamp() if deadline else None,attempt,
                        urgent=bool(priority_at and (priority_at-self.at).total_seconds() <= 1800)):
                    status,raw=fetch(*args)
            except (OSError,requests.RequestException,ValueError) as exc:
                status,raw=None,b''
                error=exc;meta['error']=type(exc).__name__
                if isinstance(exc,kalshi_client.LocalHold):
                    meta['local_hold']=str(exc)
            end=self.clock()
            meta.update(end=end,status=status,sha256=k.digest(raw))
            self.report['calls'].append(meta)
            with (self.run/(name+'.body')).open('xb') as out:out.write(raw)
            write(self.run/(name+'.json'),meta)
            if k.aware(end)<k.aware(start):raise ValueError('Clock moved backwards')
            if recovery is not None:recovery.finish(ticket,'HTTP 200' if status==200 else 'Failed')
            if status==429 and kind in ('discovery','prices'):self.throttled=True
            if "local_hold" in meta or not kalshi_client.retryable(status) or attempt or not self.retry_budget:return status,raw
            if recovery is not None and recovery.enabled():
                if not recovery.eligible(status,error) or (deadline and (deadline-k.aware(end)).total_seconds()<=3):return status,raw
                ticket=recovery.reserve('NFL public read',str(status or type(error).__name__))
                if not ticket:return status,raw
            self.retry_budget-=1
            self.pause(2)
            if ticket and not recovery.enabled():
                recovery.finish(ticket,'Paused')
                return status,raw

    def schedule_week(self,w):
        key=str(w)
        prev=self.state['weeks'].get(key)
        reason=schedule_due(prev,self.at)
        current=prev
        if reason:
            folder,r=schedule.capture(self.data/'schedules',YEAR,w,
                transport=lambda url:self.request(reason,self.nfl,(url,)),clock=self.clock)
            self.report['schedules'][key]=[reason,folder.name]
            if r['error']:raise ValueError(r['error'])
            current=extract(folder,w)
            if prev and {(g['game_id'],g['home'],g['away']) for g in prev['games']}!={(g['game_id'],g['home'],g['away']) for g in current['games']}:
                raise ValueError('Official game population changed, inspect week')
            self.state['weeks'][key]=current
            if not prev or current['games']!=prev['games']:
                self.state['publish'][key]=folder.name
        if not current:return []
        if any(g['result']['state']=='unresolved' and not (
                g['phase']=='INGAME' and g['result']['issues']==['Unsupported game phase']
                and g['kickoff'] and k.aware(g['kickoff'])<=self.at)
               for g in current['games']):
            self.issue('NFL.com '+key,'Unresolved official result')
        if not reason:
            path=self.data/'schedules'/current['source']
            if path.parent!=self.data/'schedules' or extract(path,w)!=current:
                raise ValueError('Saved schedule failed replay')
        self.report['schedules'].setdefault(key,['reuse',current['source']])
        if k.aware(current['at'])>k.aware(self.clock()):raise ValueError('Future receipt')
        return current['games']

    def publish(self):
        if not self.state['publish']:return
        engine=RefreshPerformance(self.data/'performance',self.clock,schedule_cache_data=self.data)
        enrolled={e['payload']['week'] for e in engine.events() if e['kind']=='import' and e['payload']['season']==YEAR}
        for key,folder in list(self.state['publish'].items()):
            w=int(key)
            if w not in enrolled:
                del self.state['publish'][key]
                continue
            try:
                path=self.data/'schedules'/folder
                if path.parent!=self.data/'schedules' or extract(path,w)!=self.state['weeks'][key]:raise ValueError('Schedule mismatch')
                engine.record_schedule_capture(path,YEAR,w)
                result=engine.save_report(YEAR,w,self.clock())
                self.report['changed'].append([w,result['report_id']])
                del self.state['publish'][key]
            except Exception as exc:self.issue('Performance '+key,exc)

    def catalog(self,deadline=None):
        records=[]
        def get(route,params,purpose):
            status,raw=self.request('discovery',self.kalshi,(route,params),priority_at=deadline)
            item=dict(purpose=purpose,route=route,params=params,status=status,raw=raw,sequence=len(records)+1)
            records.append(item)
            return k.payload(item)
        get('/series/'+k.SERIES,{},'series')
        params=dict(series_ticker=k.SERIES,status='open',limit=1000)
        seen=set()
        for _ in range(k.MAX_PAGES):
            data=get('/markets',params,'catalog')
            cursor=data.get('cursor','')
            if not cursor:break
            if not isinstance(cursor,str) or cursor in seen:raise ValueError('Bad catalog cursor')
            seen.add(cursor)
            params=dict(params,cursor=cursor)
        return [m for m,_ in k.catalog(records)[1]]

    def prices(self,due):
        if not due:return
        markets=self.catalog(min(k.aware(g['kickoff']) for g in due))
        by_game={}
        for m in markets:
            try:teams,team,day=board.strict_market(m,board.MATCHING_VERSION)
            except (KeyError,ValueError,TypeError):continue
            by_game.setdefault((teams,day,team),[]).append(m)
        for g in sorted(due,key=lambda x:k.aware(x['kickoff'])):
            if g.get('post'):
                post.add_markets(self,g,markets,by_game,identity(g))
            game_id=g['game_id']
            row=self.report['prices'][game_id]
            for team in (g['home'],g['away']):
                try:
                    options=by_game.get((*identity(g),team),[])
                    if len(options)!=1:raise ValueError('No unique market')
                    m=options[0]
                    if m['status'] not in ('active','open'):raise ValueError('Inactive market')
                    ticker=m['ticker']
                    stop=k.aware(g['kickoff'])
                    status,raw=self.request('prices',self.kalshi,('/markets/'+ticker+'/orderbook',{'depth':100}),stop)
                    call=self.report['calls'][-1]
                    if status!=200:raise ValueError('Request failed')
                    if k.aware(call['end'])>=stop:raise ValueError('Response after cutoff')
                    offers=k.book_view(json.loads(raw),ticker)
                    ask=k.number(offers['yes']['offer_price'],True)
                    bid=1-k.number(offers['no']['offer_price'],True)
                    if bid>ask:raise ValueError('Crossed book')
                    q=dict(ticker=ticker,started=call['started'],received=call['end'],bid=str(bid),ask=str(ask),
                           midpoint=str((ask+bid)/2),call=len(self.report['calls'])-1,run=self.run.name)
                    row['quotes'][team]=q
                    if team==g['home'] and 0<(stop-k.aware(call['end'])).total_seconds()<=600:
                        self.state['candidates'][game_id]=dict(q,kickoff=g['kickoff'],home=team,away=g['away'])
                except Exception as exc:
                    row['errors'][team]=str(exc)[:90]
                    self.issue('Kalshi '+team,exc)
            self.state['latest'][game_id]=row

    def validate_close(self,gid,q):
        folder=self.root/'runs'/q['run']
        if folder.parent!=self.root/'runs' or folder.is_symlink():raise ValueError('Invalid run path')
        receipt=read(folder/'receipt.json')
        source=receipt['prices'][gid]
        original=source['quotes'][q['home']]
        if q!=dict(original,**{x:source['game'][x] for x in ('kickoff','home','away')}):
            raise ValueError('Changed closing quote')
        stop=k.aware(q['kickoff'])
        if not (k.aware(q['started'])<=k.aware(q['received'])<stop and
                stop-k.aware(q['received'])<=timedelta(minutes=10)):raise ValueError('Closing window mismatch')
        call=receipt['calls'][q['call']]
        raw=(folder/f"call-{q['call']:03d}.body").read_bytes()
        if (call['status']!=200 or call['started']!=q['started'] or call['end']!=q['received']
            or call['request'][0]!='/markets/'+q['ticker']+'/orderbook' or k.digest(raw)!=call['sha256']):
            raise ValueError('Closing receipt mismatch')
        view=k.book_view(json.loads(raw),q['ticker'])
        ask=k.number(view['yes']['offer_price'],True)
        bid=1-k.number(view['no']['offer_price'],True)
        if bid>ask or (bid+ask)/2!=k.number(q['midpoint'],True):raise ValueError('Invalid midpoint')

    def process(self):
        games=[]
        for w in self.weeks:
            if self.include_post and self.at>=REG_END:break
            try:games.extend(self.schedule_week(w))
            except Exception as exc:self.issue('NFL.com '+str(w),exc)
        if self.include_post:games.extend(post.collect(self,schedule_due))
        due=[]
        for g in games:
            gid=g['game_id']
            if not g['kickoff']:continue
            if gid not in self.state['closed'] and (g['final'] or g['phase'] in ('IN_PROGRESS','INGAME')) and self.at<k.aware(g['kickoff']):
                self.issue('NFL.com '+str(g['week']),'Game underway before listed kickoff')
                self.state['closed'][gid]=self.report['closed'][gid]=dict(game=g,quote=None)
                continue
            if gid in self.state['closed'] and self.state['closed'][gid]['game']['kickoff']!=g['kickoff']:
                self.issue('NFL.com '+str(g['week']),'Kickoff changed after closure · review required')
                continue
            if self.at>=k.aware(g['kickoff']):
                if gid not in self.state['closed']:
                    c=self.state['candidates'].get(gid)
                    if c and any(c[x]!=g[x] for x in ('home','away','kickoff')):c=None
                    if c:
                        try:self.validate_close(gid,c)
                        except Exception as exc:
                            self.issue('Closing benchmark',exc)
                            c=None
                    self.state['closed'][gid]=self.report['closed'][gid]=dict(game=g,quote=c)
                continue
            if gid in self.state['closed']:continue
            current=slot(g,self.at)
            if not current or self.state['slots'].get(gid)==current:continue
            self.state['slots'][gid]=current
            self.report['prices'][gid]=dict(game=g,slot=current,quotes={},errors={})
            due.append(g)
        try:self.prices(due)
        except Exception as exc:
            self.issue('Kalshi discovery',exc)
            for g in due:
                gid=g['game_id']
                self.state['latest'][gid]=self.report['prices'][gid]
        try:self.publish()
        except Exception as exc:self.issue('Performance',exc)

    def execute(self):
        self.run.mkdir(parents=True)
        write(self.run/'started.json',dict(at=self.at.isoformat(),version=1))
        self.state=read(self.path) if self.path.exists() else dict(weeks={},slots={},publish={},latest={},closed={},candidates={})
        if self.state.get('last'):
            gap=(self.at-k.aware(self.state['last'])).total_seconds()
            if gap<0:raise ValueError('Clock regression')
            if gap>390:self.issue('Collector','Gap since '+self.state['last'])
        if not self.state.get('last') and any(x!=self.run for x in self.run.parent.iterdir()):
            self.issue('Collector','Prior run without saved state. Inspect previous attempts.')
        self.process()
        self.report['end']=self.clock()
        if k.aware(self.report['end'])<self.at:raise ValueError('Clock moved backwards')
        self.state['last']=self.report['end']
        self.state['last_issues']=self.report['issues']
        write(self.run/'receipt.json',self.report)
        update(self.path,self.state)
        return self.report

def run(data,*,clock,nfl,kalshi,recovery,preload,pause=time.sleep):
    def make_tick():
        return Tick(data,clock,nfl,kalshi,pause,recovery=recovery)
    tick=make_tick()
    if tick.at>=END:return
    tick.root.mkdir(exist_ok=True)
    status=tick.root/'health.json'
    def health(state,note):
        update(status,dict(at=clock(),state=state,note=note))
    try:
        with recovery.writer.open('r+b') as lock:
            try:
                if recovery.acquire(lock,'NFL writer',END.timestamp()):
                    tick=make_tick()
                    if tick.at>=END:return
            except BlockingIOError:
                health('Busy','NFL update in progress. Next check in five minutes.')
                return
            health('Running','Checking schedules and due games')
            report=tick.execute()
        if report['changed']:
            try:recovery.warm(preload)
            except Exception as exc:
                tick.issue('Performance preload',exc)
                write(tick.run/'preload-failure.json',dict(at=clock(),error=str(exc)))
        issues=report['issues']
        note=f"{sum(not c.get('local_hold') for c in report['calls'])} calls · {len(report['prices'])} game{'s' if len(report['prices'])!=1 else ''} due · {len(report['changed'])} reports updated"
        if issues:note+=' · '+' / '.join(' '.join(i) for i in issues[:3])
        health('Review' if issues else 'OK',note)
    except Exception as exc:
        health('Failed',str(exc)[:180])
        raise
