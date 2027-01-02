"""COOPER evidence capture from an injected, already-open page. No browser startup."""
import datetime as dt
import email.policy
import fcntl
import hashlib
import json
import os
import re
import time
import uuid
from email.parser import BytesParser
from cooper_archive import Games, require, safe_reason
from zoneinfo import ZoneInfo

URL = "https://www.natesilver.net/p/cooper-college-basketball-predictions"
CT = ZoneInfo("America/Chicago")
UTC = dt.timezone.utc

def now():
    return dt.datetime.now(UTC).isoformat()

def write(path, data):
    tmp = path.with_suffix(".tmp-" + uuid.uuid4().hex)
    with tmp.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

def record(path, obj):
    write(path, json.dumps(obj, indent=2).encode())

def parse(source):
    h = Games()
    h.feed(source)
    return h.span.strip(), h.rows

def verify(blob, expected):
    require(0 < len(blob) <= 64000000, "archive_size")
    msg = BytesParser(policy=email.policy.default).parsebytes(blob)
    found = []
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            data = part.get_payload(decode=True)
            if b'away_p_win' in data:
                parsed = parse(data.decode(part.get_content_charset() or "utf-8"))
                if parsed[1]:
                    found.append(parsed)
    require(found and all(x == expected for x in found), "missing_or_conflicting_archive_frame")

def state(frame, day):
    view = frame.evaluate("""() => {
      const q = s => document.querySelector(s);
      const next = [...document.querySelectorAll('.ct-pager button')].find(b=>b.textContent.trim()==='Next');
      return [q('select[aria-label="Date"]').value,q('select[aria-label="Conference"]').value,
              next ? next.disabled : null, q('table.ct-t').outerHTML+(q('.ct-pager')?.outerHTML||''),
              [...document.querySelectorAll('table.ct-t tbody tr')].map(r=>
                [...r.querySelectorAll('[data-tid]')].map(e=>e.dataset.tid))];
    }""")
    require(view[:2] == [day,""], "wrong_date_filter_or_pager")
    span, rows = parse(view[3])
    ids = view[4]
    require(len(rows)==len(ids) and all(len(x)==2 and all(x) and x[0]!=x[1] for x in ids), "missing_team_ids")
    return span, rows, ids, view[2]

def visible(frame):
    # A child document can render normally inside a hidden outer iframe.
    while frame.parent_frame is not None:
        element=frame.frame_element()
        if not element.is_visible() or not element.evaluate("""el => {
            for(let e=el;e;e=e.parentElement)
                if(e.hidden || e.inert || e.getAttribute('aria-hidden')==='true' ||
                   getComputedStyle(e).opacity==='0') return false;
            return true;
        }"""):
            return False
        frame=frame.parent_frame
    return True

def choose(page):
    # A frame can be replaced between enumeration and inspecting its controls.
    # Retry the entire selection so two visible tables can never be collapsed.
    for n in range(4):
        try:
            return _choose_once(page)
        except Exception as exc:
            Error = getattr(page, "frame_error", ())
            if not isinstance(exc, Error) or page.is_closed() or n == 3 or not any(t in str(exc).lower() for t in (
                    "frame was detached", "frame has been detached", "target page, context or browser has been closed",
                    "execution context was destroyed")):
                raise
            page.wait_for_timeout(350)
    raise RuntimeError("unstable frames")

def _choose_once(page):
    candidates=[]
    for f in page.frames:
        if not f.locator('select[aria-label="Date"]').count():
            continue
        button=f.get_by_role("button",name="Table",exact=True)
        if button.count()==1 and button.is_visible() and visible(f) and "Upcoming games" in f.locator("body").inner_text():
            candidates.append(f)
    require(len(candidates)<=1, "multiple_visible_games_frames")
    return candidates[0] if candidates else None

def mark(log,stage,page=1):
    if log is None:
        return
    previous=log.get('diagnostic',{})
    log['diagnostic']=dict(stage=stage,page=page,last_ok=previous.get('stage'),
                           entered=now(),target=log['day'])
    if 'transitions' in previous:
        log['diagnostic']['transitions'] = previous['transitions']

def finish_trace(log,action,reason=None):
    d=log.get('diagnostic')
    if not d:
        return
    end=dt.datetime.now(UTC)
    d.update(outcome=action,ended=end.isoformat(),
             elapsed_ms=round((end-dt.datetime.fromisoformat(d['entered'])).total_seconds()*1000))
    if reason:
        d['reason']=reason
    else:
        d['last_ok']=d['stage']

# Never use these samples for admission or to decide whether to click again.
_TABLE_SAMPLE = r"""() => {
    const pressed = label => {
        const buttons = [...document.querySelectorAll('button')]
            .filter(b => b.textContent.trim() === label);
        const value = buttons.length === 1 && buttons[0].getAttribute('aria-pressed');
        return value === 'true' ? true : value === 'false' ? false : null;
    };
    return {date: document.querySelector('select[aria-label="Date"]')?.value,
            range: document.querySelector('.ct-page-range')?.innerText?.slice(0,24),
            table: pressed('Table'), capsules: pressed('Capsules'),
            rows: document.querySelectorAll('table.ct-t tbody tr').length,
            hidden: document.hidden, focused: document.hasFocus()};
}"""


def table_sample(frame):
    try:
        view = frame.evaluate(_TABLE_SAMPLE)
        if type(view) is dict and type(view.get('rows')) is int and 0 <= view['rows'] <= 10000:
            return filter_diagnostic(dict(rows=view['rows'], date=view.get('date'), range=view.get('range'),
                        **{k: view.get(k) if type(view.get(k)) is bool else None
                        for k in ('table', 'capsules', 'hidden', 'focused')}))
    except Exception:
        pass
    return None


def activate_table(frame, button, log, *, early_key=None):
    clicked = button.get_attribute('aria-pressed') != 'true'
    if log is None:
        if clicked:
            button.click()
        return
    trace = log['activation'] = dict(requested=clicked)
    probe = None
    try:
        if clicked:
            try:
                probe = frame.evaluate_handle("""key => {
                    const controller = new AbortController();
                    const seen = {pointerdown:false, pointerup:false, click:false};
                    for (const name of Object.keys(seen))
                        window.addEventListener(name, e => {
                            if (e.isTrusted && e.composedPath().some(el =>
                                el.matches?.('button') && el.textContent.trim() === 'Table'))
                                seen[name] = true;
                        }, {capture:true, passive:true, signal:controller.signal});
                    let finish;
                    try {
                        if (key) finish = window[key]?.();
                    } catch {}
                    return () => {
                        controller.abort();
                        let early = null;
                        try {
                            const sample = finish?.();
                            if (sample) {
                                const {pointerdown, pointerup, click} = sample;
                                if ([pointerdown, pointerup, click].every(v => typeof v === 'boolean'))
                                    early = {pointerdown, pointerup, click};
                            }
                        } catch {}
                        return {seen, early};
                    };
                }""", early_key)
            except Exception:
                pass
            button.click()
            trace['returned'] = True
    finally:
        if probe is not None:
            try:
                result = probe.evaluate('finish => finish()')
                keys = ('pointerdown', 'pointerup', 'click')
                for field, name in (('seen', 'events'), ('early', 'early_events')):
                    events = result.get(field)
                    if type(events) is dict and all(type(events.get(k)) is bool for k in keys):
                        trace[name] = {k: events[k] for k in keys}
            except Exception:
                pass
            finally:
                try:
                    probe.dispose()
                except Exception:
                    pass
        trace['after'] = table_sample(frame)


def open_table(page,log=None,*,early_key=None):
    mark(log,'frame_lookup')
    deadline=time.monotonic()+65
    page.wait_for_timeout(4000)
    next_scroll=time.monotonic()+1
    while True:
        frame=choose(page)
        if frame is not None and frame.locator('select[aria-label="Date"] option').count():
            break
        require(time.monotonic()<deadline, "check_login_or_game_frame")
        if time.monotonic()>=next_scroll:
            page.evaluate("window.scrollBy(0, Math.max(400, window.innerHeight*0.65))")
            next_scroll=time.monotonic()+1.5
        page.wait_for_timeout(500)
    mark(log,'table_activation')
    button=frame.get_by_role("button",name="Table",exact=True)
    activate_table(frame, button, log, early_key=early_key)
    return frame

# Keep the probe in the original document. A Frame can survive navigation,
# but its JSHandle cannot. Never infer missed delivery from elapsed time.
_NEXT_PROBE = r"""({day, span, ids}) => {
    const one = s => {
        const xs = document.querySelectorAll(s);
        return xs.length === 1 ? xs[0] : null;
    };
    const next = () => {
        const xs = [...document.querySelectorAll('.ct-pager button')]
            .filter(b => b.textContent.trim() === 'Next');
        return xs.length === 1 ? xs[0] : null;
    };
    const read = () => {
        const b = next();
        return {
            date: one('select[aria-label="Date"]')?.value ?? null,
            conference_clear: one('select[aria-label="Conference"]')?.value === '',
            range: one('.ct-pager .ct-page-range')?.textContent.trim() ?? null,
            enabled: b ? !b.matches(':disabled,[aria-disabled="true"]') : null,
            ids: [...document.querySelectorAll('table.ct-t tbody tr')].map(r =>
                [...r.querySelectorAll('[data-tid]')].map(e => e.dataset.tid))
        };
    };
    const original = next(), table = one('table.ct-t'), pager = one('.ct-pager');
    const initial = read(), html = table?.outerHTML, controls = pager?.outerHTML;
    const matchesSaved = view => view.date === day && view.conference_clear && view.enabled &&
        view.range === span && JSON.stringify(view.ids) === JSON.stringify(ids);
    const controller = new AbortController();
    let down = false, up = false, clicks = 0, other = 0, recovered = false;
    let pointer, released, anyDown = false, anyUp = false;
    const listen = (name, fn) => window.addEventListener(name, fn,
        {capture: true, passive: true, signal: controller.signal});
    listen('pointerdown', e => {
        anyDown = true;
        down = e.isTrusted && e.composedPath().includes(original);
        pointer = e.pointerId;
        up = false;
    });
    listen('pointerup', e => {
        anyUp = true;
        released = next();
        up = e.isTrusted && pointer === e.pointerId && e.composedPath().includes(released);
    });
    listen('click', e => {
        if (e.composedPath().includes(original) ||
            e.composedPath().some(el => el.matches?.('button') && el.textContent.trim() === 'Next'))
            clicks++;
        else other++;
    });
    // Optional observations must never participate in the guarded action.
    const flag = get => {
        try {
            const value = get();
            return typeof value === 'boolean' ? value : null;
        } catch { return null; }
    };
    const missed = () => down && up && !clicks && !other && original !== null &&
        !original.isConnected && released !== original && released === next();
    return {
        sample: () => ({...read(), anyDown, anyUp, down, up, clicks, other, recovered, missed: missed(),
                        hidden: flag(() => document.hidden), focused: flag(() => document.hasFocus())}),
        recover: () => {
            const b = next();
            // Check and activate in ONE browser task. A delayed update, a
            // delivered click, or any uncertainty about the old view vetoes it.
            if (recovered || !missed() || !b || !table || !pager ||
                !matchesSaved(initial) || !matchesSaved(read()) ||
                one('table.ct-t') !== table || one('.ct-pager') !== pager ||
                table.outerHTML !== html || pager.outerHTML !== controls ||
                !b.getClientRects().length || getComputedStyle(b).visibility !== 'visible')
                return false;
            recovered = true;
            b.click();
            return true;
        },
        close: () => controller.abort()
    };
}"""


def _remaining(deadline):
    ms = int((deadline - time.monotonic()) * 1000)
    if ms <= 0:
        raise TimeoutError
    return ms


def _wait_table(frame, log, i, expect, old, deadline):
    mark(log, 'first_row', i)
    frame.locator("table.ct-t tbody tr").first.wait_for(timeout=30000 if i == 1 else _remaining(deadline))
    if i > 1 or frame.locator(".ct-pager").count():
        mark(log, 'page_range', i)
        frame.locator(".ct-pager .ct-page-range").filter(
            has_text=re.compile(rf"^{expect}[–-]")).wait_for(timeout=30000 if i == 1 else _remaining(deadline))
    if old:
        # Filters and range can change before the old rows are replaced.
        frame.wait_for_function("""old => {
            const xs = Array.from(document.querySelectorAll("table.ct-t tbody tr [data-tid]"),
                                  x => x.dataset.tid);
            return xs.length > 0 && JSON.stringify(xs) !== JSON.stringify(old);
        }""", arg=old, timeout=_remaining(deadline))


def filter_diagnostic(view):
    """Keep arbitrary provider text out of the date and pager diagnostics."""
    for key, pattern in [('date', r'[0-9]{4}-[0-9]{2}-[0-9]{2}'), ('range', r'[0-9]{1,3}[–-][0-9]{1,3}')]:
        value = view.get(key)
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            view[key] = None
    return view


def _advance(page, frame, log, i, expect, before):
    # Only actual click and table waits qualify for the external retry policy.
    mark(log, 'active_frame', i)
    trace = dict(page=i, expected=expect)
    log['diagnostic'].setdefault('transitions', []).append(trace)
    start = time.monotonic()
    deadline = start + 30
    probe = None

    def sample(label):
        point = trace[label] = dict(frame='unknown', ms=round((time.monotonic() - start) * 1000))
        active = choose(page)
        point['frame'] = 'same' if active is frame else 'missing' if active is None else 'changed'
        require(active is frame, 'active_frame_changed')
        point['document'] = 'unconfirmed'
        view = probe.evaluate('p => p.sample()')
        point.update(document='same', ms=round((time.monotonic() - start) * 1000))
        ids = view.pop('ids')
        point.update(rows=len(ids), ids_sha256=hashlib.sha256(json.dumps(ids).encode()).hexdigest())
        for key in ('hidden', 'focused', 'anyDown', 'anyUp'):
            if type(view.get(key)) is not bool:
                view[key] = None
        point.update(filter_diagnostic(view))
        require(view['date'] == log['day'] and view['conference_clear'], 'wrong_date_filter_or_pager')
        return ids

    try:
        probe = frame.evaluate_handle(_NEXT_PROBE, dict(day=log['day'], span=before[0], ids=before[2]))
        ids = sample('before')
        require(trace['before']['enabled'] and trace['before']['range'] == before[0]
                and ids == before[2], 'wrong_date_filter_or_pager')
        mark(log, 'next_page', i - 1)
        frame.locator('.ct-pager').get_by_role('button', name='Next', exact=True).click(
            timeout=_remaining(deadline))
        mark(log, 'active_frame', i)
        current = sample('returned')
        after = trace['returned']
        if after['missed'] and after['enabled'] and after['range'] == before[0] and current == ids:
            # The probe starts after page_write. Check for changed forecast
            # cells in that gap as well as the in-document check during replay.
            require(state(frame, log['day']) == before, 'changed_during_save')
            _remaining(deadline)
            trace['activated'] = probe.evaluate('p => p.recover()')
            sample('checked')
        _wait_table(frame, log, i, expect, [t for pair in ids for t in pair], deadline)
        page.wait_for_timeout(450)
        mark(log, 'active_frame', i)
        settled_ids = sample('settled')
        settled = trace['settled']
        require(settled['clicks'] == 1 and settled['enabled'] is not None, 'wrong_date_filter_or_pager')
        return settled['range'], settled_ids, not settled['enabled']
    except Exception:
        if probe is not None:
            try:
                sample('failure')
            except Exception:
                pass  # Retain the original failure, including timeout eligibility.
        raise
    finally:
        if probe is not None:
            try:
                probe.evaluate('p => p.close()')
                probe.dispose()
            except Exception:
                pass  # A detached document also disposes its listeners.


def capture(page, day, folder, log, frame=None, page_signatures=None):
    log.setdefault('day',day)
    if frame is None: frame=open_table(page,log)
    mark(log,'date_option')
    date = frame.locator('select[aria-label="Date"]')
    require(date.locator(f'option[value="{day}"]').count()==1, "day_unavailable")
    future='observed_date' in log
    prior_day=date.input_value()
    changing=prior_day!=day
    # Compare live team identities, independent of formatting or score changes.
    teams=frame.locator('table.ct-t tbody tr [data-tid]')
    previous=teams.evaluate_all('xs=>xs.map(x=>x.dataset.tid)') if changing else []
    # A retry may start on a date we never captured. Its rows can reappear
    # on any target page, even after a genuinely fresh first page.
    prior_pairs = {tuple(sorted(pair)) for pair in zip(previous[::2], previous[1::2])}
    if changing and page_signatures is not None:
        if prior_pairs:
            page_signatures.setdefault(frozenset(prior_pairs), prior_day)
        for signature, observed_day in page_signatures.items():
            if observed_day == prior_day:
                prior_pairs.update(signature)
    mark(log,'select_date')
    if changing:date.select_option(day)
    mark(log,'select_conference')
    conference=frame.locator('select[aria-label="Conference"]')
    if conference.input_value()!="":conference.select_option("")
    mark(log,'snapshot_setup')
    cdp = page.context.new_cdp_session(page)
    seen = set()
    for i in range(1,21):
        expect = len(seen)+1
        if i == 1:
            _wait_table(frame, log, i, expect, previous, time.monotonic()+30)
            page.wait_for_timeout(450)
        else:
            settled = _advance(page, frame, log, i, expect, before)
        mark(log,'active_frame',i)
        require(choose(page) is frame, "active_frame_changed")
        mark(log,'table_state',i)
        before = state(frame,day)
        span, rows, ids, last = before
        if i > 1:
            require(settled == (span, ids, last), 'changed_during_save')
        keys = {tuple(sorted(x)) for x in ids}
        require(keys.isdisjoint(prior_pairs), "unchanged_table")
        require(len(keys)==len(rows) and not keys.intersection(seen), "overlap")
        if page_signatures is not None:
            # A paginated date finishes on its last page. A stale first page
            # after the switch can differ from that last page yet still be old.
            # A score repaint or row reorder does not establish a new slate.
            signature=frozenset(keys)
            require(page_signatures.setdefault(signature,day)==day,"unchanged_table")
        single = i==1 and not span and last is None and 0<len(rows)<=25
        require(single or 0<len(rows)<=25 and (last or len(rows)==25) and
                span.replace("–","-")==f"{expect}-{expect+len(rows)-1}", "page_gap_or_size")
        require(all(all(cell or (future and k in (2,5)) for k,cell in enumerate(row))
                    for row in rows), "empty_cell")
        default=date.evaluate("el=>el.querySelector('option[selected]')?.value || ''")
        start = now()
        mark(log,'browser_snapshot',i)
        data = cdp.send("Page.captureSnapshot",{"format":"mhtml"})["data"].encode()
        received = now()
        mark(log,'snapshot_state',i)
        require(choose(page) is frame and before==state(frame,day), "changed_during_save")
        mark(log,'snapshot_validation',i)
        verify(data,(span,rows))
        confirmed_short=False
        if single and frame.locator("div.ct-more:empty").count()==1 and not frame.locator(".ct-pager, .ct-page-range").count():
            from cooper_archive import read_page
            mark(log,'short_archive',i)
            archived,shadow=read_page(data,'.mhtml',advance=future,isolate=future)
            confirmed_short=(archived['short'] and shadow is None
                and (future or (len(archived['filters'])==2 and set(archived['filters'])=={('Date',default),('Conference','')}))
                and [[t[1] for t in g['teams']] for g in archived['games']]==ids
                and frame.locator('div.ct-more:empty').count()==1
                and not frame.locator('.ct-pager, .ct-page-range').count())
            if confirmed_short:
                span=f"1–{len(rows)}"
                last=True
        name = f"COOPER-{day}-{i:02}.mhtml"
        mark(log,'page_write',i)
        write(folder/name,data)
        seen.update(keys)
        log["pages"].append(dict(file=name, rows=len(rows), positions=span,
            sha256=hashlib.sha256(data).hexdigest(),started=start,received=received,
            selected_date=day,terminal=last))
        log["pages"][-1]["live"]=dict(day=day,conference="",ids=ids,rows=rows,default_date=default)
        record(folder/"progress.json",log)
        if single:
            if confirmed_short:
                log["pagination"]="single_short_table"
            else:
                log["warning"]="terminal_unconfirmed"
            return len(seen)
        if last:
            require(len(seen)>0 and state(frame,day)==before, "unstable_terminal")
            return len(seen)
    raise ValueError("page_limit")


def daily(page, root, inbox, day, *, retry=0):
    """Record a single dated attempt. The caller supplies private, isolated directories."""
    from cooper_window import collect
    from cooper_retry import retry_kind
    require(type(retry) is int and 0 <= retry <= 2, "retry_limit")
    require(day == dt.datetime.now(CT).date().isoformat(), "day_changed")
    require(not root.resolve().is_relative_to(inbox.resolve()) and
            not inbox.resolve().is_relative_to(root.resolve()), "separate_store_required")
    with (root/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        local = root/"attempts"/day
        require(not (root/"attempts").is_symlink() and not local.is_symlink(), "unsafe_store")
        if retry:
            previous = local if retry == 1 else local/"retry1"
            old = json.loads((previous/"result.json").read_bytes())
            require(old["day"] == day and retry_kind(old,root,dt.datetime.now(CT)), "not_retryable")
            local = local/f"retry{retry}"
        local.mkdir(mode=0o700,parents=True)
        log = dict(day=day,started=now(),retry=retry,status="incomplete",pages=[],authority="diagnostic only")
        if retry:
            log['prior_sha256']=hashlib.sha256((previous/'result.json').read_bytes()).hexdigest()
        phase = "table"
        try:
            require(page.url.split("?")[0].rstrip("/")==URL,"unexpected_redirect")
            log["games"]=collect(page,day,local,log)
            require(dt.datetime.now(CT).date().isoformat()==day,"date_changed")
            phase="delivery"
            require(inbox.is_dir(),"inbox_unavailable")
            dest=inbox/(day+"-"+uuid.uuid4().hex[:10])
            log["destination"]=dest.name
            dest.mkdir(mode=0o700)
            for item in log["pages"]:
                data=(local/item["file"]).read_bytes()
                require(hashlib.sha256(data).hexdigest()==item["sha256"],"local_change")
                write(dest/item["file"],data)
            log.update(status="review_unconfirmed" if "warning" in log else "saved_locally",finished=now(),session=dest.name)
            record(dest/"manifest.json",log)
            return log
        except Exception as exc:
            log.update(status="needs_review",reason=safe_reason(exc),finished=now())
            if phase=="delivery" and isinstance(exc,OSError):
                log["reason"]="delivery_interruption"
            if 'future' not in log:
                finish_trace(log,"failed",log['reason'])
                log['window_error']=log['reason']
            raise
        finally:
            record(local/"result.json",log)
