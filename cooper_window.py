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
        sample = c.table_sample(frame)
        if sample:
            m['at_failure'] = {k: sample.pop(k) for k in ('date', 'rows', 'range')}
            m['table_at_failure'] = sample
    except Exception:pass

def ready_default(page, frame, today):
    """Observe the initial table before an advance-only visit changes dates."""
    c.require(c.choose(page) is frame, 'active_frame_changed')
    # A Playwright Frame can survive navigation. Pin its current document and
    # date control, and never reselect a date to coax a stalled table along.
    probe = frame.evaluate_handle("""() => ({
        date: document.querySelector('select[aria-label="Date"]'),
        previous: null
    })""")
    try:
        result = frame.wait_for_function(r"""([probe, today]) => {
            const one = s => {
                const items = document.querySelectorAll(s);
                return items.length === 1 ? items[0] : null;
            };
            const date = one('select[aria-label="Date"]');
            if (!date || date !== probe.date || date.value !== today ||
                one('select[aria-label="Conference"]')?.value !== '' ||
                document.querySelector('[aria-label="Find a team"]')?.value)
                return 'changed';
            const table = one('table.ct-t');
            const rows = [...(table?.querySelectorAll('tbody tr') || [])];
            const ids = rows.map(r => [...r.querySelectorAll('[data-tid]')].map(e=>e.dataset.tid));
            const count = rows.length;
            const pager = one('.ct-pager');
            const span = one('.ct-page-range')?.textContent.trim().replace('–','-');
            const next = pager && [...pager.querySelectorAll('button')]
                .filter(b=>b.textContent.trim()==='Next');
            const complete = pager ? span==='1-'+count && next.length===1 &&
                (count===25 || next[0].disabled) :
                !document.querySelector('.ct-pager,.ct-page-range') && one('div.ct-more:empty');
            if (!complete || !count || count>25 || date.disabled ||
                rows.some(r=>!r.getClientRects().length || getComputedStyle(r).visibility!=='visible') ||
                ids.some(pair=>pair.length!==2 || !pair[0] || !pair[1] || pair[0]===pair[1])) {
                probe.previous = null;
                return false;
            }
            const signature = JSON.stringify([span, ids]);
            const stable = probe.previous === signature;
            probe.previous = signature;
            return stable && ids;
        }""", arg=[probe, today], polling=250, timeout=8000)
        try:
            ids = result.json_value()
        finally:
            result.dispose()
        c.require(ids != 'changed', 'wrong_date_filter_or_pager')
        c.require(c.choose(page) is frame, 'active_frame_changed')
        pairs = {tuple(sorted(pair)) for pair in ids}
        c.require(len(pairs)==len(ids), 'overlap')
        return frozenset(pairs)
    finally:
        probe.dispose()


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
    # One initial observation per targeted visit, regardless of target count.
    initial_failure = None
    # Keep the regular daily workflow, including its original unavailable-day receipt.
    try:
        if only is not None:
            if today in menu and any(day>today and day in only for day in menu):
                trace = dict(day=today)
                c.mark(trace, 'initial_table', 0)
                try:
                    signature = ready_default(page, frame, today)
                    page_signatures[signature] = today
                    c.finish_trace(trace, 'ready')
                    trace['diagnostic']['rows'] = len(signature)
                except Exception as exc:
                    c.finish_trace(trace, 'failed', reason(exc))
                    failure_state(page, trace)
                    d = trace['diagnostic']
                    initial_failure = dict(error=reason(exc), started=d['entered'], finished=d['ended'],
                                           diagnostic=d, table_at_failure=trace.get('table_at_failure'), at_failure=trace.get('at_failure'))
                log['initial_table'] = trace['diagnostic']
            return 0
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
            if initial_failure:
                log['future'][day] = dict(initial_failure, diagnostic=dict(initial_failure['diagnostic'], target=day))
                continue
            target=folder/'future'/day
            m=dict(day=day,observed_date=today,started=c.now(),pages=[],authority='diagnostic only',
                   lead_days=(dt.date.fromisoformat(day)-dt.date.fromisoformat(today)).days)
            try:
                c.mark(m,'prepare')
                target.mkdir(parents=True)
                c.require(dt.datetime.now(c.CT).date().isoformat()==today,'date_changed')
                c.mark(m,'frame_lookup')
                current = c.choose(page)
                c.require(only is None or current is frame, 'active_frame_changed')
                m['games']=c.capture(page,day,target,m,current,page_signatures)
                rows=extract(target,m,lambda stage,i:c.mark(m,stage,i),isolate=True)
                if only is not None:
                    # The current date can be several transitions away from the
                    # opening table. Even one reused matchup can be stale.
                    prior_pairs = {pair for signature, observed in page_signatures.items()
                                   if observed != day for pair in signature}
                    c.require(prior_pairs.isdisjoint(
                        tuple(sorted(t[1] for t in row['teams'])) for row in rows
                    ), 'unchanged_table')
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
                                        finished=c.now(),diagnostic=m['diagnostic'],
                                        table_at_failure=m.get('table_at_failure'),at_failure=m.get('at_failure'))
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
