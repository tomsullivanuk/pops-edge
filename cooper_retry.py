"""Limited COOPER-only retries. No rewrites of original attempts."""
import datetime as dt,fcntl
import cooper_capture as c
from cooper_proof import read,raw,sha,verify,HISTORIC

def timeout(d):
    return (d.get('reason')=='TimeoutError' and d.get('outcome')=='failed'
            and d.get('stage') in ('first_row','page_range','next_page'))
def active(root,now):
    try:
        return (dt.time(8)<=now.time()<dt.time(9) and (root/'enabled').is_file()
                and (root/'browser-recovery').read_bytes()==b'1'
                and (root.parent/'recovery-3a/enabled').read_bytes()==b'1')
    except OSError:return False
def retry_kind(old,root,now):
    if old.get('status')!='needs_review':return
    if old.get('reason')=='network_interruption' and not old.get('pages'):return 'network'
    if (active(root,now) and old.get('reason')=='TimeoutError' and timeout(old.get('diagnostic',{}))
            and old['day']==now.date().isoformat() and not old.get('destination') and not old.get('session')
            and not old.get('warning') and not old.get('window_error')):
        return 'browser'

def dispatch(root,action,folder,*,recovery):
    # Use the same pause switch and journal. Never fall back to an unguarded action.
    r=recovery
    if r.root.resolve()!=(root.parent/'recovery-3a').resolve():return False
    r.limits['COOPER browser']=2
    ticket=r.reserve('COOPER browser','Table or page timeout')
    if not ticket:return False
    result='Failed'
    try:
        if not active(root,dt.datetime.now(c.CT)):
            result='Paused';return False
        action()
        data=read(folder/'result.json')
        if data['status']=='saved_locally':result='Validated'
        return True
    finally:r.finish(ticket,result)

def imported(root,inbox,day,now):
    folder=root/'imports'
    if not (folder/'status.json').exists():return
    sessions=read(folder/'status.json')['sessions']
    names=[s for s in sessions if s.startswith(day)]
    if len(names)!=1:return
    name=names[0]
    info=sessions[name]
    if info.get('issues')!=0 or info['status']!='ranges_complete':return
    r=read(folder/name/'latest.json')
    m=read(inbox/name/'manifest.json')
    if name not in HISTORIC and not m.get('retry'):return
    proof=verify(root,name,m,r['pages'],now)
    c.require(r['session']==name and r['status']=='ranges_complete' and not r['issues'] and not r['missing']
              and r['unique_games']==info['games']==m['games'] and r.get('date_proof',proof)==proof
              and r['files']=={p['file']:p['sha256'] for p in m['pages']},'import_changed')
    for h in proof['hashes']:
        c.require(sha(raw(folder/name/(h+'.bin')))==h,'import_bytes')
        rec=read(folder/name/(h+'.json'))
        c.require(rec==r['receipts'][h] and rec['sha256']==h and
                  dt.datetime.fromisoformat(m['finished'])<=dt.datetime.fromisoformat(rec['received'])<=dt.datetime.fromisoformat(r['scanned'])<=now,'import_receipt')
    return dict(day=day,session=name,games=m['games'],received=max(x['received'] for x in r['receipts'].values()))

def pending(data,now,index):
    """Only previously timed-out tables, after ten minutes and within the retry budget."""
    if data.get('window_error') or index not in range(1,3-int(data.get('retry',0))):
        return set()
    if (now-dt.datetime.fromisoformat(data['finished'])).total_seconds()<600:
        return set()
    if set(data['future'])!={d for d in data['available_dates'] if d>data['day']}:
        return set()
    return {k for k,v in data['future'].items() if v.get('error')=='TimeoutError'
            and timeout(v.get('diagnostic',{}))}


def advance_retry(root,base,prior,day,targets,index,*,page):
    from cooper_window import collect
    c.require(type(index) is int and index in (1,2) and targets,'retry_limit')
    folder=base/f'advance{index}'
    with (root/'lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        c.require(active(root,dt.datetime.now(c.CT)) and day==dt.datetime.now(c.CT).date().isoformat(),'outside_window')
        original=read(base/'result.json')
        c.require(original['day']==day and prior==(base if index==1 else base/'advance1'),'retry chain')
        previous=read(prior/'result.json')
        allowed=pending(original,dt.datetime.now(c.CT),index)
        if index==2:
            c.require(previous['prior_sha256']==sha(raw(base/'result.json')) and
                      previous['day']==day and not previous.get('window_error') and
                      set(previous['future'])==set(previous['targets'])==allowed,'retry chain')
            allowed={k for k,v in previous['future'].items()
                     if v.get('error')=='TimeoutError' and timeout(v.get('diagnostic',{}))}
        c.require(targets==allowed,'retry targets')
        folder.mkdir(mode=0o700)
        m=dict(day=day,started=c.now(),status='needs_review',authority='diagnostic only',pages=[],
               retry=index,targets=sorted(targets),prior_sha256=sha(raw(prior/'result.json')))
        try:
            c.require(page.url.split('?')[0].rstrip('/')==c.URL,'unexpected_redirect')
            collect(page,day,folder,m,only=targets)
            c.require(not m.get('window_error') and set(m['future'])==targets,'date_menu_review')
            if all(not (v.get('error') or v.get('rejected')) for v in m['future'].values()):
                m['status']='saved_locally'
        except Exception as e:m['reason']=c.safe_reason(e)
        finally:
            m['finished']=c.now()
            c.record(folder/'result.json',m)

def advances(root,base,prior,data,now,*,retry=None):
    """Replay existing attempts. Any new attempt requires an injected handler."""
    day=data['day']
    menu=data.get('available_dates',[])
    if data.get('window_error') or not menu or set(data['future'])!={x for x in menu if x>day}:return data
    merged=dict(data,future=dict(data['future']))
    for idx in range(1,3-int(data.get('retry',0))):
        targets={k for k,v in merged['future'].items() if v.get('error')=='TimeoutError' and timeout(v.get('diagnostic',{}))}
        if not targets:break
        folder=base/f'advance{idx}'
        if not folder.exists():
            if retry is None or not active(root,now) or (now-dt.datetime.fromisoformat(data['finished'])).total_seconds()<600:break
            if not retry(base,prior,day,targets,idx,folder):break
        m=read(folder/'result.json')
        c.require(m['prior_sha256']==sha(raw(prior/'result.json')) and m['day']==day and not m.get('window_error')
                  and set(m['future'])==targets and set(m['targets'])==targets,'retry chain')
        for target,v in m['future'].items():
            if not v.get('error'):
                c.require(sha(raw(folder/'future'/target/'snapshot.json'))==v['sha256'],'retry changed')
            merged['future'][target]=v
        prior=folder;data=m
    return merged
