"""Bounded diagnostic recovery and local transition alerts for COOPER."""
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess
import uuid
from pathlib import Path

import cooper_capture as c
from cooper_health import assess
import cooper_retry as cr

def read(file):
    return json.loads(file.read_bytes())

def deliver(folder, source, recovered, inbox, now):
    m=read(source)
    day=now.date().isoformat()
    c.require(m['day']==day and m['status']=='needs_review' and
              m.get('reason') in ('delivery_interruption','inbox_unavailable') and
              'warning' not in m and 0<len(m['pages'])<=20,'unsafe_replay')
    count=0
    files=[]
    for i,item in enumerate(m['pages'],1):
        name=f'COOPER-{day}-{i:02}.mhtml'
        end=count+item['rows']
        last=i==len(m['pages'])
        path=folder/name
        c.require(item['file']==name and not path.is_symlink() and path.is_file()
                  and 0<path.stat().st_size<=64000000 and item['selected_date']==day
                  and 0<item['rows']<=25 and (last or item['rows']==25)
                  and item['terminal'] is last and item['positions'].replace('–','-')==f'{count+1}-{end}'
                  and hashlib.sha256(path.read_bytes()).hexdigest()==item['sha256'],'invalid_retained_file')
        count=end
        files.append(path)
    c.require(m['games']==count,'incomplete_capture')
    if not inbox.is_dir():
        raise OSError('inbox unavailable')
    plan=folder/'delivery-plan.json'
    if not plan.exists():
        session=m.get('destination',day+'-'+uuid.uuid4().hex[:10])
        c.record(plan,dict(session=session,source=hashlib.sha256(source.read_bytes()).hexdigest(),planned=c.now()))
    p=read(plan)
    session=p['session']
    c.require(re.fullmatch(day+'-[a-f0-9]{10}',session) and
              p['source']==hashlib.sha256(source.read_bytes()).hexdigest(),'changed_plan')
    dest=inbox/session
    c.require(not dest.is_symlink(),'link')
    dest.mkdir(exist_ok=True)
    manifest=dest/'manifest.json'
    c.require(not manifest.is_symlink(),'link')
    for file,item in zip(files,m['pages']):
        target=dest/file.name
        c.require(not target.is_symlink(),'link')
        if not target.exists():
            c.require(not manifest.exists(),'sealed_destination')
            data=file.read_bytes()
            c.require(hashlib.sha256(data).hexdigest()==item['sha256'],'changed_source')
            c.write(target,data)
        c.require(hashlib.sha256(target.read_bytes()).hexdigest()==item['sha256'],'destination_conflict')
    c.require({f.name for f in dest.glob('*.mhtml')}=={f.name for f in files},'unexpected_pages')
    pending=folder/'delivery-ready.json'
    if not pending.exists():
        c.record(pending,dict(m,status='saved_locally',session=session,delivery_verified=c.now(),
                              original_failure=m['reason'],original_digest=p['source']))
    final=read(pending)
    c.require(final['pages']==m['pages'] and final['session']==session and
              final['original_digest']==p['source'],'changed_receipt')
    if manifest.exists():
        c.require(read(manifest)==final,'manifest_conflict')
    else:
        c.record(manifest,final)
    c.record(recovered,final)

def daily_check(root,inbox,now,*,capture,recovery):
    day=now.date().isoformat()
    if not (root/'enabled').is_file():
        return 'DISABLED','No daily capture expected.'
    base=root/'attempts'/day
    for index in range(3):
        folder=base if not index else base/f'retry{index}'
        status=folder/'result.json'
        if not status.exists():
            return assess(root,inbox,now,folder)
        recovered=folder/'delivery-result.json'
        data=read(status)
        c.require(data['day']==day,'wrong_day')
        if recovered.exists():
            return assess(root,inbox,now,folder,recovered)
        reason=data.get('reason')
        if data['status']!='needs_review':
            return assess(root,inbox,now,folder)
        if reason in ('inbox_unavailable','delivery_interruption') and data.get('games') and not data.get('warning'):
            try:
                deliver(folder,status,recovered,inbox,now)
            except OSError:
                return 'LOCAL ONLY','Storage unavailable. Retained files will be checked again today.'
            return assess(root,inbox,now,folder,recovered)
        if index<2 and (base/f'retry{index+1}/result.json').exists() and cr.timeout(data.get('diagnostic',{})):
            continue
        kind=cr.retry_kind(data,root,now)
        if kind=='browser' and (any(inbox.glob(day+'-*')) or any((root/'imports').glob(day+'-*'))):
            return assess(root,inbox,now,folder)
        if not kind or index==2:
            return assess(root,inbox,now,folder)
        if (base/f'retry{index+1}').exists():
            continue
        if not dt.time(8)<=now.time()<dt.time(9):
            return 'FAILED','Network interruption outside the morning retry window.'
        elapsed=(now-dt.datetime.fromisoformat(data['finished'])).total_seconds()
        if elapsed<600:
            return 'RETRYING','Waiting ten minutes before a fresh browser session.'
        def run():
            try:capture('daily',retry=index+1,expected_day=day)
            except SystemExit:
                if not (base/f'retry{index+1}'/'result.json').exists():
                    raise RuntimeError('missing retry receipt')
        if kind=='browser':
            if not cr.dispatch(root,run,base/f'retry{index+1}',recovery=recovery):return 'REVIEW','Browser retry paused or unavailable.'
        else:run()
        now=dt.datetime.now(c.CT)
    raise ValueError('attempt state')

def advance_note(data):
    """Bounded, sanitized context for the existing health report."""
    from cooper_archive import advance_reason
    if data.get('window_error'):
        return ' COOPER advance date menu could not be verified.'
    errors=[]
    for day,entry in sorted(data.get('future',{}).items()):
        if entry.get('rejected'):
            label=dt.date.fromisoformat(day).strftime('%b %d')
            count=len(entry['rejected'])
            total=int(entry['games'])
            errors.append(f'{label} · Probability check withheld {count} of {total} forecasts')
            continue
        if 'error' not in entry:
            continue
        label=dt.date.fromisoformat(day).strftime('%b %d')
        detail=advance_reason(entry)
        d=entry.get('diagnostic',{})
        page,row=d.get('page'),d.get('row')
        if type(page)==int and 1<=page<=20:
            detail+=f' (page {page}'
            if type(row)==int and 1<=row<=25:
                detail+=f', row {row}'
            detail+=')'
        errors.append(f'{label} · {detail}')
    if not errors:
        return ''
    return ' COOPER · '+'. '.join(errors[:4])+('. More dates in receipt.' if len(errors)>4 else '.')


def check(root,inbox,now,*,capture,recovery,advance):
    def retry(base,prior,day,targets,idx,folder):
        return cr.dispatch(root,lambda:advance(root,base,prior,day,targets,idx),folder,recovery=recovery)
    state,note=daily_check(root,inbox,now,capture=capture,recovery=recovery)
    if state in ('SAVED','NO GAMES','PREDICTIONS PENDING','REVIEW','FAILED','LOCAL ONLY'):
        from cooper_window import summary
        folder=root/'attempts'/now.date().isoformat()
        for current in (folder/'retry2',folder/'retry1',folder):
            if (current/'result.json').exists():
                data={}
                try:
                    data=read(current/'result.json')
                    if data.get('retry') and state=='SAVED':
                        if not cr.imported(root,inbox,data['day'],now):
                            return 'REVIEW','Browser retry saved. Import verification pending.'
                        note='Recovered after the morning failure. '+note
                    if state=='FAILED' and cr.timeout(data.get('diagnostic',{})):
                        hit=cr.imported(root,inbox,data['day'],now)
                        if hit:
                            state='SAVED'
                            note=f"Recovered by separate import · {hit['games']} games. Morning timeout preserved."
                        else:note='Timed out at '+data['diagnostic']['stage']+'. Morning receipt retained.'
                    merged=cr.advances(root,folder,current,data,now,retry=retry) if state!='FAILED' else data
                    if merged['future']!=data['future']:
                        for day,v in data['future'].items():
                            if not v.get('error'):
                                c.require(cr.sha(cr.raw(current/'future'/day/'snapshot.json'))==v['sha256'],'snapshot_changed')
                        data=merged
                        note+=' Advance browser retry recorded.'
                        if advance_note(data):raise ValueError('advance review')
                    else:note+=summary(current,data)
                except Exception:
                    try:
                        detail=advance_note(data)
                    except (ValueError,KeyError,TypeError,AttributeError):
                        detail=''
                    note+=detail or ' Future forecast coverage incomplete or unverified. Inspect the morning receipt.'
                    if state in ('SAVED','NO GAMES'):
                        state='REVIEW'
                break
    return state,note

def announce(folder,day,state,note,send):
    path=folder/'alert-state.json'
    prior=read(path) if path.exists() else {}
    bad=state not in ('PENDING','SAVED','DISABLED','NO GAMES')
    if state=='PENDING':
        return
    if bad and (prior.get('state'),prior.get('day'))!=(state,day):
        send("Pops’ Edge • COOPER • "+state,note)
    elif prior.get("state")=="SYNC" and state=="DISABLED":
        send("Pops’ Edge • Health report restored","Report written on Mini. Capture remains disabled.")
    elif state=='SAVED' and prior.get('bad'):
        send("Pops’ Edge • COOPER restored",note)
    c.record(path,dict(state=state,day=day,bad=bad))

def run(root,inbox,*,capture,recovery,advance,send,mirror):
    folder=root/'health'
    folder.mkdir(exist_ok=True)
    with (folder/'check.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        now=dt.datetime.now(c.CT)
        day=now.date().isoformat()
        if not (root/'enabled').is_file() and (folder/'latest.json').exists():
            try:
                prev=read(folder/'latest.json')
                last=dt.datetime.fromisoformat(prev['checked'])
                if (prev['state']=='DISABLED' and last.date()==now.date() and
                    last.time()>=dt.time(8,30) and prev.get('mirror')=='written on Mini' and
                    prev.get('notifications')=='checked'):
                    return
            except Exception:
                pass
        try:
            state,note=check(root,inbox,now,capture=capture,recovery=recovery,advance=advance)
        except Exception as exc:
            state,note='REVIEW','Could not verify the attempt. Inspect retained files before taking action.'
            print(c.now(),type(exc).__name__,flush=True)
        checked=dt.datetime.now(c.CT)
        msg=f'COOPER • {checked:%Y-%m-%d %H:%M %Z}\n{state}\n{note}\nCheck the date. A stale report means the check or sync is unverified.\n'
        data=dict(checked=checked.isoformat(),state=state,note=note,mirror='pending')
        if 'Recovered' in note:
            try:
                hit=cr.imported(root,inbox,day,checked)
                if hit:data['recovered']=hit
            except Exception:pass
        c.record(folder/'latest.json',data)
        try:
            if not inbox.is_dir():raise OSError()
            mirror(inbox/'COOPER-Health.txt',msg.encode())
            data['mirror']='written on Mini'
        except OSError:
            data['mirror']='unavailable'
        try:
            if data['mirror']=='unavailable' and state in ('SAVED','PENDING','DISABLED','NO GAMES'):
                announce(folder,day,'SYNC','Health report unavailable in iCloud. Check the Mini.',send)
            else:
                announce(folder,day,state,note,send)
            data['notifications']='checked'
        except Exception:
            data['notifications']='dispatch failed'
        c.record(folder/(day+'.json'),data)
        c.record(folder/'latest.json',data)
        if data['notifications']=='dispatch failed' or data['mirror']=='unavailable':
            return 2
        return 0
