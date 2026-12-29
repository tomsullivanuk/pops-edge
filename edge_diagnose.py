"""Read-only receipt investigation. Only fixed text and validated dates leave the process."""
from datetime import datetime,date
from zoneinfo import ZoneInfo
from pathlib import Path
from html import escape
import json,subprocess

CT=ZoneInfo("America/Chicago")
PAIR=('COOPER','COOPER health')

def stamp(value):
    dt=datetime.fromisoformat(value)
    if dt.tzinfo is None: raise ValueError()
    return dt.timestamp()

def report(root,rows,now):
    # Only correlate the exact capture receipt and a current, same-day health result.
    day=datetime.fromtimestamp(now,CT).date().isoformat()
    folder=root/'attempts'/day
    for path in (folder/'retry2',folder/'retry1',folder):
        if (path/'result.json').is_file():break
    capture=json.loads((path/'result.json').read_bytes())
    health=json.loads((root/'health/latest.json').read_bytes())
    started=stamp(capture['started'])
    checked=stamp(health['checked'])
    if not (capture['day']==day==datetime.fromtimestamp(started,CT).date().isoformat()
            and rows['COOPER'][2]==started and rows['COOPER'][1]=='needs_review'
            and capture['status']=='needs_review' and health['state']=='REVIEW'
            and rows['COOPER health'][1]=='REVIEW'
            and started<=stamp(capture['finished'])<=rows['COOPER health'][2]<=checked<=now
            and now-checked<=1200 and capture.get('reason')=='day_unavailable'
            and capture['pages']==[] and not capture.get('warning')
            and health['note'].startswith('No games on the ESPN schedule at capture time.')
            and 'Future forecast coverage incomplete or unverified' in health['note']):
        return
    expected={date.fromisoformat(d).isoformat() for d in capture['available_dates'] if d>day}
    future=capture['future']
    if not expected or set(future)!=expected or capture.get('window_error'):return
    failed=sorted(d for d,item in future.items() if item.get('error')=='TimeoutError')
    if not failed:return
    dates=', '.join(date.fromisoformat(d).strftime('%b %d') for d in failed)
    count=f'{len(failed)} of {len(expected)} future dates timed out'
    summary=f'{count} ({dates}). ESPN had no games for the capture day.'
    detail='The date menu loaded. The receipt does not identify the browser step that timed out.'
    if rows.get('COOPER import',[''])[0]=='Healthy':
        detail+=' The import scan succeeded but does not confirm those forecasts.'
    action='Check the date selector and table loading in the dedicated Chrome profile.'
    return dict(title='COOPER future forecasts',summary=summary,detail=detail,action=action,
                signature=day+'/'+'|'.join(failed),keys=list(PAIR),urgent=True)

def nfl_gap(root,source):
    health=json.loads((root/'health.json').read_bytes())
    if health['state']!='Review' or stamp(health['at'])!=source:return
    path=max((root/'runs').glob('*/receipt.json'))
    run=json.loads(path.read_bytes())
    if not 0<=source-stamp(run['end'])<=90 or len(run['issues'])!=1:return
    name,issue=run['issues'][0]
    if name!='Collector' or not issue.startswith('Gap since '):return
    seconds=stamp(run['start'])-stamp(issue.removeprefix('Gap since '))
    if not 390<seconds<86400*365:return
    return (f'{seconds/60:.1f} minutes between collector runs.',
            'The latest run finished. Its only reported issue was the interval between runs. Missed observations remain unverified.',
            'Check the next collector receipt and any overlapping NFL update.')

def catalog(root,source):
    import hashlib,re
    run=max((root/'NCAA-pilot-202612/archive').glob('20*Z-*/start.json')).parent
    if stamp(json.loads((run/'start.json').read_bytes())['started'])!=source:return
    report=json.loads((run/'report.json').read_bytes())
    if report['issues']!=[{'reason':'ValueError: unexpected or duplicate ticker','source':'catalog'}]:return
    n=report['counts'].get('source_incomplete')
    if type(n)!=int or n<=0 or n!=len(report['games']):return
    files=list(run.glob('markets-*.json'))
    if len(files)!=1 or files[0].name!='markets-0.json':return
    meta=json.loads(files[0].read_bytes())
    raw=(run/'markets-0.raw').read_bytes()
    if meta['status']!=200 or hashlib.sha256(raw).hexdigest()!=meta['sha256']:return
    tickers=set()
    rejected=0
    for m in json.loads(raw)['markets']:
        t,event=m['ticker'],m['event_ticker']
        if t in tickers or not t.startswith(event+'-') or not re.fullmatch('[A-Z0-9-]+',t):return
        tickers.add(t)
        if not re.fullmatch(r'KXNCAAMBGAME-[0-9]{2}[A-Z]{3}[0-9]{2}[A-Z0-9]+',event):
            if not re.fullmatch(r'KXNCAAMBGAME-[0-9]{2}[A-Z]{3}[0-9]{2}[A-Z0-9]+(-[A-Z0-9]+)+',event):return
            rejected+=1
    if not rejected:return
    return dict(summary=f'Catalog rejected. {n} games lack market coverage for this run.',
        detail=f'{rejected} of {len(tickers)} unique tickers reference event codes containing an extra hyphen. The collector rejects that format.',
        action='Review hyphenated event parsing and keep duplicate checks in place.',
        signature='hyphenated catalog',urgent=True)

def investigate(data,root,advice,periodic):
    now=data['checked']
    rows=data['rows']
    current={k for k in data['active'] if rows.get(k,[''])[0] in ('Attention','Unknown')}
    results={}
    if current.issuperset(PAIR):
        try:
            item=report(root,rows,now)
            if item:
                results['COOPER window']=item
                current.difference_update(PAIR)
        except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
            pass
    for k in sorted(current):
        reason=rows[k][1]
        detail='See the last job record below. The cause is unconfirmed.'
        if k=='Reader':
            detail='The local Operations probe failed. Downstream checks cannot be verified.'
        elif reason=='Overdue':
            detail='The last status is older than the expected interval plus its grace period.'
        elif k=='Snapshot':
            detail='The reader responded without a current, usable status summary.'
        elif k=='COOPER health' and 'COOPER' not in current:
            try:
                h=json.loads((root/'health/latest.json').read_bytes())
                if h.get('recovered') and h['state']==reason and stamp(h['checked'])==rows[k][2]:
                    detail=h['note'][:380]
            except (KeyError,ValueError,OSError,TypeError):pass
        elif k=='COOPER health' and 'COOPER' in current:
            detail='Capture and health both need review. A common cause could not be verified.'
        elif k in ('ESPN','NCAA Kalshi'):
            other='ESPN' if k=='NCAA Kalshi' else 'NCAA Kalshi'
            if rows.get(other,[''])[0]=='Healthy':
                detail=f'{other} reported success. Inspect this source separately.'
        results[k]=dict(title=k,summary=reason,detail=detail,
            action=advice.get(k,'Check the job receipt and schedule in Operations.'),
            signature=reason,keys=[k],urgent=k=='Reader')
        if k=='NCAA Kalshi' and reason=='Review':
            try:
                finding=catalog(root.parent,rows[k][2])
                if finding:results[k].update(finding)
            except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
                pass
        if k=='NFL collector' and reason=='Review' and periodic is not None:
            try:
                gap=nfl_gap(periodic,rows[k][2])
                if gap:
                    results[k].update(summary=gap[0],detail=gap[1],action=gap[2],signature='gap')
            except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
                pass
    return results

def process(data,prev,root,advice,send,*,notice,periodic):
    items=investigate(data,root,advice,periodic)
    prior=prev.get('diagnoses',{})
    log=prev.get('alerts',[])[:49]
    # Retain dispatch identity through reader outages and gaps in upstream observations.
    sent={k:v for k,v in prev.get('dispatched',{}).items()
          if any(data['active'].get(n,{}).get('start')==s for n,s in v['starts'].items())}
    due=[]
    for k,item in items.items():
        starts={n:data['active'][n]['start'] for n in item['keys']}
        token=dict(starts=starts,signature=item['signature'])
        item['token']=token
        if sent.get(k)==token:
            item['delivery']='Dispatched'
        elif item['urgent'] or (prior.get(k,{}).get('token')==token and
                data['checked']-prev['checked']>=240):
            due.append(k)
        else:item['delivery']='Awaiting confirmation'
    if due:
        first=items[due[0]]
        title=first['title'] if len(due)==1 else f'{len(due)} checks need review'
        msg=(first['summary']+' '+first['action'] if len(due)==1 else
             ', '.join(items[k]['title'] for k in due)+'. Open Operations for details.')
        try:
            if any('MLB' in key.upper() for key in due):send(title,msg)
            else:notice(send,title,msg)
            state='Dispatched'
            for k in due:sent[k]=items[k]['token']
        except (OSError,subprocess.SubprocessError):
            state='Dispatch failed'
        for k in due:items[k]['delivery']=state
        log.insert(0,dict(at=data['checked'],title=title,message=msg,state=state))
    data.update(diagnoses=items,dispatched=sent,alerts=log)

def render(data,when):
    lines=[]
    for d in data.get('diagnoses',{}).values():
        start=min(d['token']['starts'].values())
        lines.append('<li><b>'+escape(d['title'])+'</b> · '+escape(d['summary'])+
            '<div>'+escape(d['detail'])+'</div><div>'+escape(d['action'])+
            '</div><small>First detected '+when(start)+' · '+escape(d['delivery'])+'</small></li>')
    if data.get('investigation_failed'):lines.append('<li>Investigation unavailable. Review the source checks.</li>')
    if data.get('alerts'):
        recent=''.join('<li>'+when(e['at'])+' · '+escape(e['state'])+' · '+escape(e['title'])+
            ' · '+escape(e['message'])+'</li>' for e in data['alerts'][:10])
        lines.append('<li><details><summary>Recent Mac notifications</summary><ol>'+recent+'</ol></details></li>')
    return lines
