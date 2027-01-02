"""Private prospective NCAA observations. No inbox, advance, alert or scoring writes."""
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path
from zoneinfo import ZoneInfo
import fcntl
import hashlib
import json
import os
import re
import uuid

import cooper_capture as capture
from cooper_archive import extract, require
from ncaa_view import (BAD, CT, game_day_matches, game_probabilities, imported,
                       instant, read, registry_for)

UTC = timezone.utc
ET = ZoneInfo("America/New_York")
MARGIN = timedelta(minutes=10)


def plan(tips):
    """Reserve the earliest wave. Minimize game-weighted age within each cap."""
    if not tips:
        return []
    morning = tips[0].astimezone(CT).replace(hour=8, minute=0, second=0, microsecond=0)
    slots = sorted({(t.astimezone(CT) - MARGIN - timedelta(minutes=10)).replace(
        minute=10, second=0, microsecond=0) for t in tips})
    slots = [s for s in slots if s >= morning + timedelta(minutes=70)]
    if len(slots) < 3:
        return slots

    def age(chosen):
        return sum((tip - max([morning] + [s for s in chosen if s + MARGIN <= tip])
                    for tip in tips), timedelta())

    def best(extra):
        return min(([slots[0], *tail] for tail in combinations(slots[1:], extra)), key=age)

    two, three = best(1), best(2)
    return three if age(two) - age(three) >= timedelta(minutes=30 * len(tips)) else two


def signature(event):
    return [event['id'], event['away']['id'], event['home']['id'],
            event['neutral'], event['tip']]


def upcoming(event, at):
    return (event['state'] == 'pre' and event['status'] == 'STATUS_SCHEDULED'
            and at + MARGIN <= instant(event['tip']))


def scan(root, at):
    """Only the scheduled run in this hour. An incomplete run never selects an older price."""
    archive = root / 'NCAA-pilot-202612'
    prefix = at.astimezone(UTC).strftime('%Y%m%dT%H')
    folder, = [p for p in (archive / 'archive').glob(prefix + '*')
               if re.fullmatch(prefix + r'05[0-5]\dZ-[0-9a-f]{32}', p.name)]
    start = datetime.strptime(folder.name[:16], '%Y%m%dT%H%M%SZ').replace(tzinfo=UTC)
    report = read(folder / 'report.json')
    end = instant(report['finished'])
    require(not folder.is_symlink() and report['version'] == 'ncaa-pilot-3'
            and report['authority'] == 'none' and start <= end <= at, 'scan')
    day = at.astimezone(CT).date().isoformat()
    label = 'schedule-' + day
    events = [e for e in report['games'] if e['schedule'] == label]
    require(len(events) == report['days'][day] == len({e['id'] for e in events})
            and label not in report.get('blocked_schedules', [])
            and not any(i['source'].startswith(label) or i['source'] in ('schedule', day)
                        for i in report['issues']), 'schedule')
    for e in events:
        require(start <= instant(e['observed']) <= end and e['id']
                and instant(e['tip']).astimezone(ET).date().isoformat() == day, 'event')
    registry = registry_for(archive, report['registry_sha256'], unique=True)
    game_day_matches(folder, day, registry, events, [])
    return folder, report, events, registry, start, end


def quote(event, data, at):
    _, report, events, _, start, end = data
    try:
        ticker = event['candidate_home_yes']
        received = instant(event['received'])
        if (ticker and event['book'] == 'observed' and event['match'] in ('exact', 'alias')
                and start <= received <= end <= at < instant(event['tip'])
                and at - received <= timedelta(minutes=15)
                and 0 < float(event['bid']) < float(event['ask']) < 1
                and report['markets'][ticker]['status'] == 'active'
                and sum(e.get('candidate_home_yes') == ticker for e in report['games']) == 1):
            return {k: event[k] for k in ('candidate_home_yes', 'bid', 'ask', 'received')}
    except BAD:
        pass
    return None

def earlier_starts(root, at, events):
    """A later schedule correction cannot reopen an observed in-progress game."""
    day = at.astimezone(CT).date().isoformat()
    starts = {}
    archive = root / 'NCAA-pilot-202612/archive'
    for folder in archive.glob('20*Z-*'):
        if not re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{32}', folder.name):
            continue
        run = datetime.strptime(folder.name[:16], '%Y%m%dT%H%M%SZ').replace(tzinfo=UTC)
        if run > at or run.astimezone(CT).date().isoformat() != day:
            continue
        if not (folder / 'report.json').exists():
            continue
        report = read(folder / 'report.json')
        end = instant(report['finished'])
        if end > at:
            continue
        require(not folder.is_symlink() and report['version'] == 'ncaa-pilot-3'
                and report['authority'] == 'none' and run <= end, 'prior_scan')
        for e in report['games']:
            if (e['schedule'] == 'schedule-' + day and e['id'] in events
                    and e['state'] in ('in', 'post')):
                seen = instant(e['observed'])
                require(run <= seen <= end, 'early_start')
                starts[e['id']] = min(starts.get(e['id'], seen), seen)
    return starts


def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def append(path, value):
    """One writer under the COOPER lock. A torn file never authorizes a retry."""
    with path.open('x') as stream:
        json.dump(value, stream, allow_nan=False, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    sync(path.parent)


def baseline(root, day, at, data):
    folder, _, events, registry, _, _ = data
    store = root / 'COOPER/imports'
    sessions = read(store / 'status.json')['sessions']
    name, = [key for key in sessions if key.startswith(day)]
    received, _, _ = imported(store / name, day, sessions[name], at, scoring=True)
    source = read(store / name / 'latest.json')
    games = [g for page in source['pages'] for g in page['games']]
    matches = game_day_matches(folder, day, registry, events, games)
    require(at.astimezone(CT).date() == received.astimezone(CT).date(), 'baseline_day')
    return dict(session=name, received=received.isoformat(),
                values={e['id']: games[i]['cells'] for i, e in matches.items()})


def values(cells):
    # Exclude team labels and cosmetic percentage formatting.
    return [int(cells[1]), int(cells[4]), float(cells[2][:-1]), float(cells[5][:-1]),
            cells[6], cells[7]]


def commit(directory, day, started, log, data, frozen, clock):
    folder, report, events, registry, _, end = data
    games = extract(directory, log, isolate=True)
    for item in log['pages']:
        require(item['live']['default_date'] == day and sorted(item['archive_defaults']) ==
                [('Conference', ''), ('Date', day)], 'stale_date')
    matches = game_day_matches(folder, day, registry, events, games)
    rows = {}
    for i, e in matches.items():
        g = games[i]
        received = instant(g['received'])
        require(end <= started <= received, 'chronology')
        if not upcoming(e, started) or frozen.get(e['id']) != signature(e):
            continue
        prob = game_probabilities(g['cells'], g['position'], False)
        if prob.get('bounded') or prob.get('withheld'):
            continue
        try:
            values(g['cells'])
        except BAD:
            continue
        rows[e['id']] = dict(event=signature(e), source=g, probabilities=prob,
                             quote=quote(e, data, started))
    validated = clock()
    require(all(started <= instant(g['received']) <= validated for g in games), 'clock')
    append(directory / 'validated.json', dict(day=day, started=started.isoformat(),
           validated=validated.isoformat(), scan=folder.name, manifest=log, rows=rows,
           report_sha256=hashlib.sha256((folder / 'report.json').read_bytes()).hexdigest()))
    digest = hashlib.sha256((directory / 'validated.json').read_bytes()).hexdigest()
    starts = earlier_starts(directory.parents[2], validated, frozen)
    append(directory / 'sealed.json', dict(digest=digest,
           starts={k: v.isoformat() for k, v in starts.items()}))
    # Post-sync witness for the complete, sealed evidence. Missing witness is ineligible.
    available = clock()
    require(available >= validated, 'clock')
    append(directory / 'witness.json', dict(available=available.isoformat()))

def observe(directory, slot, frozen, root, clock, visit):
    directory.mkdir(mode=0o700)
    sync(directory.parent)
    log = {}
    committing = False
    try:
        at = clock()
        require(slot <= at < slot + timedelta(minutes=1), 'missed')
        day = slot.date().isoformat()
        data = scan(root, at)
        closed = earlier_starts(root, at, frozen)
        started = clock()
        require(at <= started < slot + timedelta(minutes=1), 'late')
        require(any(e['id'] not in closed and upcoming(e, started) and frozen.get(e['id']) == signature(e)
                    for e in data[2]), 'no_eligible_games')
        append(directory / 'intent.json', dict(started=started.isoformat(), scan=data[0].name))
        log = dict(day=day, started=started.isoformat(), pages=[], authority='diagnostic only')
        visit(directory, log)
        committing = True
        commit(directory, day, started, log, data, frozen, clock)
    except Exception as error:
        failure = dict(at=clock().isoformat(), reason=type(error).__name__)
        if committing:
            failure.update(stage='commit', page=0, saved=len(log['pages']))
        elif log.get('diagnostic'):
            d = log['diagnostic']
            failure.update(stage=d['stage'], page=d['page'], saved=len(log['pages']))
            for key in ('activation', 'table_at_failure', 'target_closed', 'crashed'):
                if key in log:
                    failure[key] = log[key]
        append(directory / 'failure.json', failure)
        raise


def enabled(root):
    pilot = root / 'COOPER-prospective/enabled'
    try:
        return (pilot.resolve() == pilot and pilot.read_bytes() == b'1'
                and (root / 'COOPER/enabled').is_file()
                and (root / 'COOPER/browser-recovery').read_bytes() == b'1'
                and (root / 'recovery-3a/enabled').read_bytes() == b'1')
    except OSError:
        return False


# Pilot only. Install before document scripts. The listener ignores all events
# until the selected game frame arms it around the existing Table click.
_EARLY_TABLE = """(() => {
    if (window === window.top || location.protocol !== 'https:' ||
        !location.hostname.endsWith('.substackcode.com')) return;
    const controller = new AbortController();
    const now = performance.now.bind(performance);
    const seen = {pointerdown: false, pointerup: false, click: false};
    let until = 0;
    for (const name of Object.keys(seen)) {
        window.addEventListener(name, e => {
            if (!until || now() >= until || !e.isTrusted) return;
            try {
                if (e.composedPath().some(el =>
                        el.matches?.('button') && el.textContent.trim() === 'Table'))
                    seen[name] = true;
            } catch {}
        }, {capture: true, passive: true, signal: controller.signal});
    }
    // Non-enumerable, non-replaceable and one-shot within this document.
    let spent = false;
    Object.defineProperty(window, '__PROBE_KEY__', {value: () => {
        if (spent) return null;
        spent = true;
        until = now() + 15000;
        return () => {
            const complete = now() < until;
            until = 0;
            controller.abort();
            return complete ? seen : null;
        };
    }});
})()"""


def install_table_observer(page):
    try:
        key = '_cooper_' + uuid.uuid4().hex
        page.add_init_script(script=_EARLY_TABLE.replace('__PROBE_KEY__', key))
        return key
    except Exception:
        return None


def visit_today(directory, log):
    """One authorized Chrome navigation under the existing owner lock."""
    from playwright.sync_api import sync_playwright
    profile = directory.parents[2] / 'COOPER/profile'
    require(profile.is_dir() and profile.resolve() == profile, 'profile')
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            str(profile), channel='chrome', chromium_sandbox=True,
            headless=False, accept_downloads=False)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(15000)
            early_key = install_table_observer(page)
            require(enabled(directory.parents[2]), 'disabled')
            require(datetime.now(UTC) - instant(log['started']) < timedelta(minutes=1), 'late')
            capture.mark(log, 'navigation', 0)
            page.on('crash', lambda *_: log.update(crashed=True))
            page.goto(capture.URL, wait_until='domcontentloaded', timeout=60000)
            require(page.url.split('?')[0].rstrip('/') == capture.URL, 'unexpected_redirect')
            collect_today(page, directory, log, early_key=early_key)
        except Exception:
            if log.get('diagnostic'):
                log['target_closed'] = page.is_closed()
            raise
        finally:
            context.close()


def collect_today(page, directory, log, *, early_key=None):
    from cooper_window import ready_default
    frame = capture.open_table(page, log, early_key=early_key)
    capture.mark(log, 'initial_table', 0)
    try:
        ready_default(page, frame, log['day'])
        log['games'] = capture.capture(page, log['day'], directory, log, frame)
    except Exception:
        log['table_at_failure'] = capture.table_sample(frame)
        raise


def tick(root, clock, visit):
    """An hourly local wake-up. Only frozen, unspent slots can use the browser."""
    at = clock().astimezone(CT)
    if at.minute != 10 or at.hour < 9:
        return
    series = root / 'COOPER-prospective'
    day = at.date().isoformat()
    store = series / day
    owner = root / 'COOPER'
    if not (series / 'enabled').is_file():
        return
    require(series.resolve() == series and owner.resolve() == owner, 'unsafe_store')
    with (owner / 'lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        store.mkdir(mode=0o700, exist_ok=True)
        require(store.resolve() == store, 'unsafe_day')
        sync(series)
        path = store / 'plan.json'
        if not path.exists():
            try:
                data = scan(root, at)
            except BAD as exc:
                failure = store / at.strftime('unplanned-%H%M.json')
                if not failure.exists():
                    append(failure, dict(at=at.isoformat(), reason=type(exc).__name__))
                return
            closed = earlier_starts(root, at, {e['id'] for e in data[2]})
            events = [e for e in data[2] if e['id'] not in closed and upcoming(e, at)]
            slots = plan([instant(e['tip']) for e in events])
            try:
                base = baseline(root, day, at, data)
            except BAD:
                base = None
            append(path, dict(day=day, created=at.isoformat(), scan=data[0].name,
                   baseline=base, events={e['id']: signature(e) for e in events},
                   slots=[s.isoformat() for s in slots]))
        saved = read(path)
        slots = plan([instant(e[4]) for e in saved['events'].values()])
        require(saved['day'] == day and saved['slots'] == [s.isoformat() for s in slots]
                and len(slots) <= 3, 'plan_changed')
        slot = at.replace(second=0, microsecond=0)
        directory = store / slot.strftime('%H%M')
        if slot not in slots or directory.exists():
            return
        if not enabled(root):
            directory.mkdir(mode=0o700)
            append(directory / 'failure.json', dict(at=at.isoformat(), reason='disabled'))
            return
        observe(directory, slot, saved['events'], root, clock, visit)

def status(root, at):
    """Read the separate series without changing the morning inbox or historical results."""
    day = at.astimezone(CT).date().isoformat()
    store = root / 'COOPER-prospective' / day
    result = dict(day=day, enabled=enabled(root), planned=[],
                  failures=[], observations=0, changed=0, probability_changed=0, unchanged=0, first=0,
                  paired=0, latest={}, attempts=[])
    for path in sorted(store.glob('unplanned-*.json')):
        error = read(path)
        result['failures'].append([error['at'], 'planning ' + error['reason']])
    if not (store / 'plan.json').exists():
        result['state'] = 'no plan'
        return result
    saved = read(store / 'plan.json')
    require(saved['day'] == day and instant(saved['created']) <= at, 'plan_time')
    result['scheduled_games'] = len(saved['events'])
    latest = result['latest']
    base = saved['baseline']
    result['planned'] = saved['slots']
    result['baseline'] = base and base['session']
    if base:
        for key, cells in base['values'].items():
            if key not in saved['events']:
                continue
            prob = game_probabilities(cells, 1, False)
            if not prob.get('bounded') and not prob.get('withheld'):
                latest[key] = dict(cells=cells, quote=None, observed=base['received'],
                                   changed_at=None, origin='baseline')
    for stamp in saved['slots']:
        slot = instant(stamp)
        if slot > at:
            continue
        directory = store / slot.astimezone(CT).strftime('%H%M')
        if not (directory / 'witness.json').exists():
            if (directory / 'failure.json').exists():
                reason = read(directory / 'failure.json')['reason']
            elif not directory.exists() and at < slot + timedelta(minutes=1):
                continue
            else:
                reason = 'incomplete' if directory.exists() else 'missed'
            result['failures'].append([stamp, reason])
            continue
        seal = read(directory / 'sealed.json')
        witness = read(directory / 'witness.json')
        available = instant(witness['available'])
        if available > at:
            continue
        path = directory / 'validated.json'
        require(hashlib.sha256(path.read_bytes()).hexdigest() == seal['digest'], 'changed')
        receipt = read(path)
        start = instant(receipt['started'])
        require(receipt['day'] == day and slot <= start < slot + timedelta(minutes=1)
                and start <= instant(receipt['validated']) <= available, 'invalid_clock')
        counts = dict(slot=stamp, observations=0, changed=0, probability_changed=0, unchanged=0, first=0, paired=0)
        missing = {k for k, e in saved['events'].items() if start + MARGIN <= instant(e[4])}
        for key, row in receipt['rows'].items():
            event = saved['events'][key]
            require(row['event'] == event and event[0] == key, 'event_changed')
            cutoff = min(instant(event[4]), instant(seal['starts'].get(key, event[4])))
            if available >= cutoff:
                continue
            missing.discard(key)
            cells = row['source']['cells']
            prior = latest.get(key)
            category = ('first' if not prior else 'unchanged'
                        if values(cells) == values(prior['cells']) else 'changed')
            counts[category] += 1
            if prior and values(cells)[2:4] != values(prior['cells'])[2:4]:
                counts['probability_changed'] += 1
            counts['observations'] += 1
            counts['paired'] += int(row['quote'] is not None)
            latest[key] = dict(cells=cells, quote=row['quote'], observed=row['source']['received'],
                               available=witness['available'], origin=stamp,
                               changed_at=(prior['changed_at'] if category == 'unchanged'
                                           else row['source']['received'] if category == 'changed' else None))
        result['attempts'].append(counts)
        for field in counts.keys() - {'slot'}:
            result[field] += counts[field]
        counts['omitted'] = sorted(missing)
        if missing:
            result['failures'].append([stamp, 'missing eligible rows', sorted(missing)])
        elif not counts['observations']:
            result['failures'].append([stamp, 'no eligible observations'])
    result['events_refreshed'] = sum(r['origin'] != 'baseline' for r in latest.values())
    result['events_changed'] = sum(r['changed_at'] is not None for r in latest.values())
    result['no_observation'] = sorted(set(saved['events']) - set(latest))
    result['latest_paired'] = sum(r['quote'] is not None for r in latest.values())
    result['state'] = ('review' if result['failures'] else
                       'observed' if result['observations'] else 'planned')
    return result


if __name__ == '__main__':
    import sys
    os.umask(0o077)
    base = Path.home() / 'Library/Application Support/PopsEdge'
    if sys.argv[1:] == ['status']:
        print(json.dumps(status(base, datetime.now(UTC)), indent=2))
    elif len(sys.argv) == 3 and sys.argv[1] == 'status':
        day = datetime.strptime(sys.argv[2], '%Y-%m-%d').replace(tzinfo=CT)
        require(day.date() < datetime.now(CT).date(), 'completed_day_only')
        print(json.dumps(status(base, day.replace(hour=23, minute=59, second=59)), indent=2))
    elif sys.argv[1:] == ['scheduled']:
        tick(base, lambda: datetime.now(UTC), visit_today)
    else:
        raise SystemExit('Expected status or scheduled')
