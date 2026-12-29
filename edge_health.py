"""Local observer. No provider clients, credentials, imports or repair actions."""
import fcntl
import http.client
import json
import math
import os
from pathlib import Path
import tempfile
import time
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

CT = ZoneInfo('America/Chicago')
OK = {'OK','Watching','Complete','NO GAMES','success','unchanged','no-due-work',
      'complete','captured','SAVED','saved','saved_locally','SUCCESS','COMPLETED'}
WAIT = {'Busy','Running','Settling','Waiting','Started','Starting','PENDING','RETRYING','PREDICTIONS PENDING'}
BAD = {'Attention','Review','REVIEW','Interrupted','needs_review','review_unconfirmed','incomplete','SYNC','Failed','FAILED',
       'failed','error','MISSING','INCOMPLETE','LOCAL ONLY','DISABLED','partial'}
MARK = '<script type="application/json" id="ops-checks">'
ADVICE = {
    'Reader':'Check the saved reader process and local port 8766.',
    'Snapshot':'Inspect the Operations collection loop and local receipts.',
    'ELWAY inbox':'Inspect the inbox, writer and latest import before retrying.',
    'COOPER':'Check the morning capture receipt and compare separate imports.',
    'COOPER health':'Check the dated health report and future forecast coverage.',
    'COOPER import':'Inspect the last import scan and affected sessions.',
    'NFL collector':'Check the latest periodic receipt and unresolved results.',
    'NFL refresh':'Inspect Import & Refresh before any manual retry.',
    'ESPN':'Inspect the hourly schedule receipt.',
    'NCAA Kalshi':'Inspect catalog and order book receipts separately.'}

def group(key):
    if key in ('ESPN','NCAA Kalshi'): return 'ncaa'
    if key.startswith('COOPER'): return 'cooper'
    if key.startswith('MLB'): return 'mlb'
    if key in ('NFL.com','NFL Kalshi','NFL refresh'): return 'nfl'
    if key.startswith('NFL'): return 'ops'
    return 'watch'

def facts(rows,issues,at,plan):
    broken={i.split(' ')[0].lower() for i in issues}
    out={}
    for key,(_,limit) in plan.items():
        entries=rows.get(key,[])
        stamp,_,state,_=entries[0] if entries else (0,None,'Absent','')
        if group(key) in broken:
            state='Unreadable'
        elif key=='NCAA Kalshi' and state=='Quote gap':
            pass
        elif state not in OK|WAIT|BAD|{'Absent'}:
            state='Unrecognized'
        out[key]=[stamp,state,limit]
    return {'at':at,'rows':out}

def check(key,t,state,limit,now):
    if group(key)=='ops' and now>=datetime(2027,2,22,tzinfo=CT).timestamp():
        return 'Waiting','Season window ended'
    if group(key)=='ncaa' and not 1797976800<=now<datetime(2027,4,6,0,tzinfo=CT).timestamp():
        return 'Waiting','Outside collection window'
    if state=='Absent' and not limit: return 'Waiting','Event driven'
    if not isinstance(t,(int,float)) or not math.isfinite(t) or not 0<t<=now:
        return 'Unknown','Missing or invalid time'
    if state in ('Unreadable','Unrecognized'): return 'Unknown',state
    if limit and now-t>limit: return 'Attention','Overdue'
    if state=='saved_locally' and key!='COOPER': return 'Unknown','Check status'
    if state=='Quote gap': return 'Limited','Missing resting bids'
    if state in OK: return 'Healthy',state
    if state in WAIT:
        if state=='Running' and now-t>1800: return 'Attention','Long running'
        return 'Waiting',state
    if state in BAD: return 'Attention',state
    return 'Unknown','Check status'

def observe(fetch,now):
    result={}
    try:
        body=fetch()
        if '<h1>Operations</h1>' not in body: raise ValueError()
    except (OSError,http.client.HTTPException,ValueError):
        return {'Reader':['Attention','Unavailable',now]}
    result['Reader']=['Healthy','Responding',now]
    try:
        snap=json.loads(body.split(MARK,1)[1].split('</script>',1)[0])
        at=snap['at']
        if not 0<at<=now or now-at>360 or not snap['rows']: raise ValueError()
        result['Snapshot']=['Healthy','Current',at]
        for key,(t,state,limit) in snap['rows'].items():
            status,reason=check(key,t,state,limit,now)
            result[key]=[status,reason,t]
    except (ValueError,TypeError,KeyError,IndexError,AttributeError):
        return {'Reader':result['Reader'],'Snapshot':['Unknown','Stale or incomplete',0]}
    return result

def advance(prev,rows,now):
    if prev.get('checked',0)>now: raise ValueError('Clock regression')
    active=dict(prev.get('active',{}))
    history=list(prev.get('history',[]))
    for key,(status,reason,t) in rows.items():
        if status in ('Attention','Unknown'):
            if key not in active:
                active[key]=dict(start=now,reason=reason,source=t if 0<t<=now else 0)
            else:
                old=active[key]
                active[key]=dict(old,reason=reason,source=max(old['source'], t if 0<t<=now else 0))
        elif (key=='NCAA Kalshi' and status=='Limited' and reason=='Missing resting bids'
              and key in active and (t>active[key]['source'] or
                    (t==active[key]['source'] and active[key]['reason']=='Review'))):
            # Same-run reassessment is allowed only for a structurally verified gap.
            closed=active.pop(key)
            history.insert(0,[key,dict(closed,resolution='Collection verified. Quotes limited.'),now])
        elif status=='Healthy' and key in active and t>active[key]['source']:
            history.insert(0,[key,active.pop(key),now])
    return dict(checked=now,sequence=prev.get('sequence',0)+1,active=active,
                history=history[:100],rows=rows)

def run(home,request,*,diagnose=None):
    home.mkdir(mode=0o700,parents=True,exist_ok=True)
    target=home/'status.json'
    with (home/'monitor.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        prev=json.loads(target.read_bytes()) if target.exists() else {}
        try: body=request()
        except (OSError,http.client.HTTPException,ValueError): body=''
        now=time.time()
        data=advance(prev,observe(lambda:body,now),now)
        if diagnose is not None:
            try:
                diagnose(data,prev,home.parent/'COOPER',ADVICE)
            except Exception:
                data.update(investigation_failed=True,dispatched=prev.get('dispatched',{}),
                            alerts=prev.get('alerts',[]))
        with tempfile.NamedTemporaryFile(mode='w',dir=home,delete=False) as tmp:
            json.dump(data,tmp,allow_nan=False)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name,target)
        return data

def when(t):
    return datetime.fromtimestamp(t,CT).strftime('%b %d, %I:%M %p CT')

def panel(home):
    try:
        data=json.loads((home/'status.json').read_bytes())
        at=data['checked']
        if not 0<=time.time()-at<=660:
            return '<p class=warn>Monitor overdue or clock invalid. Last check '+when(at)+'. Current health unknown.</p>'
        active=data['active']
        rows=data['rows']
        diagnoses=data.get('diagnoses',{})
        covered={k for d in diagnoses.values() for k in d['keys']}
        count=len(active)-len(covered)+len(diagnoses)
        title=f'{count} open · {len(active)} flagged checks' if active else 'No open incidents'
        items=[]
        if diagnoses or data.get('alerts') or data.get('investigation_failed'):
            try:
                import edge_diagnose
                items=edge_diagnose.render(data,when)
            except Exception:
                covered=set()
                items=['<li>Diagnosis details unavailable.</li>']
        for key,v in active.items():
            if key in covered:continue
            advice=ADVICE.get(key,'Check the latest job receipt and schedule below.')
            msg=v['reason'] if key in rows and rows[key][0] in ('Attention','Unknown') else 'Awaiting fresh confirmation'
            items.append(f'<li><b>{escape(key)}</b> · {escape(msg)} since {when(v["start"])}. {advice}</li>')
        for key,(status,reason,t) in rows.items():
            if status=='Limited':
                items.append('<li>Kalshi quote availability limited. Missing resting bids. See NCAA counts below.</li>')
        past=''.join(f'<li>{escape(k)} · {escape(v["reason"])} · {when(v["start"])} to {when(end)} {escape(v.get("resolution",""))}</li>' for k,v,end in data['history'][:10])
        return (f'<article style="padding:16px;margin:16px 0"><strong>Health monitor</strong> · {title}'
                f'<div>Checked {when(at)} · Every five minutes · Observation only</div>'
                '<ul>'+''.join(items)+'</ul><details><summary>Recent recoveries</summary>'
                '<ol>'+past+'</ol>Recovery confirms operational status only. Historical gaps remain.</details></article>')
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
        return '<p class=warn>Health monitor unavailable. Check the local observation job.</p>'

def section(rows,issues,at,plan,*,home=None):
    try:
        payload=json.dumps(facts(rows,issues,at,plan),allow_nan=False).replace('<',r'\u003c')
        return (panel(home) if home is not None else '')+MARK+payload+'</script>'
    except Exception:
        return '<p class=warn>Health monitor status unavailable.</p>'
