"""One private, diagnostic archive per observation morning and game date."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import cooper_capture as c
from cooper_archive import extract, rejections, PairError, safe_reason as reason

def dates(frame):
    values=frame.locator('select[aria-label="Date"] option').evaluate_all(
        'els => els.filter(e=>!e.matches(":disabled") && e.value).map(e=>e.value)')
    c.require(values and len(set(values))==len(values) and
              all(dt.date.fromisoformat(d).isoformat()==d for d in values),'invalid_date_menu')
    return sorted(values)

def failure_state(page,m):
    try:
        frame=c.choose(page)
        if frame is None:return
        m['at_failure']=c.filter_diagnostic(frame.evaluate('''()=>({date:document.querySelector('select[aria-label="Date"]')?.value,
              rows:document.querySelectorAll('table.ct-t tbody tr').length,
              range:document.querySelector('.ct-page-range')?.innerText?.slice(0,24)})'''))
    except Exception:pass

def collect(page,today,folder,log,only=None):
    frame=c.open_table(page,log)
    c.mark(log,'date_menu',0)
    try:
        menu=dates(frame)
    except Exception as exc:
        menu=[]
        log['window_error']=reason(exc)
        c.finish_trace(log,'failed',reason(exc))
        log['menu_diagnostic']=log.pop('diagnostic')
    log['available_dates']=menu
    log['future']={}
    page_signatures={}
    # Keep the regular daily workflow, including its original unavailable-day receipt.
    try:
        if only is not None:return 0
        count=c.capture(page,today,folder,log,frame,page_signatures)
        c.finish_trace(log,'captured')
    except Exception as exc:
        failure_state(page,log)
        c.finish_trace(log,'unlisted' if reason(exc)=='day_unavailable' else 'failed',reason(exc))
        raise
    finally:
        for day in menu:
            if day<=today or (only is not None and day not in only):
                continue
            target=folder/'future'/day
            m=dict(day=day,observed_date=today,started=c.now(),pages=[],authority='diagnostic only',
                   lead_days=(dt.date.fromisoformat(day)-dt.date.fromisoformat(today)).days)
            try:
                c.mark(m,'prepare')
                target.mkdir(parents=True)
                c.require(dt.datetime.now(c.CT).date().isoformat()==today,'date_changed')
                c.mark(m,'frame_lookup')
                m['games']=c.capture(page,day,target,m,c.choose(page),page_signatures)
                rows=extract(target,m,lambda stage,i:c.mark(m,stage,i),isolate=True)
                rejected=rejections(rows)
                c.finish_trace(m,'partial' if rejected else 'verified')
                c.require(dt.datetime.now(c.CT).date().isoformat()==today,'date_changed')
                m.update(status='partial' if rejected else 'complete',finished=c.now(),predictions=rows)
                if rejected:
                    m['rejected']=rejected
                c.record(target/'snapshot.json',m)
                log['future'][day]=dict(games=len(rows),diagnostic=m['diagnostic'],
                                        sha256=hashlib.sha256((target/'snapshot.json').read_bytes()).hexdigest())
                if rejected:
                    log['future'][day]['rejected']=rejected
            except Exception as exc:
                failure_state(page,m)
                if isinstance(exc,PairError):
                    d=m['diagnostic']
                    d['position']=exc.position
                    d['row']=exc.position-25*(d['page']-1)
                if m['diagnostic'].get('outcome') in ('verified','partial'):
                    c.mark(m,'snapshot_write',len(m['pages']))
                c.finish_trace(m,'failed',reason(exc))
                log['future'][day]=dict(error=reason(exc),started=m['started'],
                                        finished=c.now(),diagnostic=m['diagnostic'],at_failure=m.get('at_failure'))
        try:
            if 'window_error' not in log:
                menu_trace=dict(day=today)
                c.mark(menu_trace,'menu_recheck',0)
                c.require(dates(c.choose(page))==menu,'menu_changed')
        except Exception as exc:
            log['window_error']=reason(exc)
            c.finish_trace(menu_trace,'failed',reason(exc))
            log['menu_diagnostic']=menu_trace['diagnostic']
    return count

def summary(folder,data):
    c.require(not data.get('window_error'),'date_menu_review')
    if 'available_dates' not in data:
        return ''
    expected={d for d in data['available_dates'] if d>data['day']}
    c.require(not data.get('window_error') and set(data['future'])==expected,'date_menu_review')
    total=0
    for day,entry in data['future'].items():
        c.require('error' not in entry and not entry.get('rejected'),'partial_window')
        path=folder/'future'/day/'snapshot.json'
        c.require(hashlib.sha256(path.read_bytes()).hexdigest()==entry['sha256'],'snapshot_changed')
        total+=entry['games']
    return f' Future forecasts: {total} across {len(expected)} dates on Mini.'
