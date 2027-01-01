"""Opt-in promotion of saved regular-season observations. No provider transport."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re

import elway_shadow as shadow
from elway_shadow import require
import nfl_excel_import as excel
from nfl_forecast_import import digest, encode, timestamp
from performance_reader import safe_path
from phone_alerts import elway_due, TRAVEL_STOP, validated


def load(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= excel.MAX_BYTES,
            'Invalid ELWAY evidence file')
    return path.read_bytes()


def read(path):
    return json.loads(load(path))


def source(data, key):
    require(re.fullmatch('[0-9a-f]{64}', key), 'Invalid workbook identity')
    folder = safe_path(data, 'forecasts/sources/' + key)
    raw = load(folder/'source.xlsx')
    receipt = read(folder/'receipt.json')
    require(key == digest(raw) == receipt['source_sha256'], 'Workbook digest mismatch')
    timing = folder/'file-time.json'
    proxy = read(timing) if timing.exists() else None
    if proxy:
        excel.timing.validate(proxy, raw, receipt['imported_at'])
    result = excel.parse(raw, proxy)
    require(timestamp(result['updated_at']) <= timestamp(receipt['imported_at']),
            'Workbook chronology mismatch')
    return result, timestamp(receipt['imported_at'])


def archive(folder):
    require(folder.is_dir() and not folder.is_symlink() and
            not any(p.name == 'failed.json' or p.suffix == '.partial' for p in folder.iterdir()),
            'Failed or partial ELWAY attempt')
    report = read(folder/'report.json')
    raw = load(folder/'capture.json')
    require(digest(raw) == report['capture_sha256'], 'Capture digest mismatch')
    return report, json.loads(raw)


def release(root, data, baseline, now):
    require(now.timestamp() < TRAVEL_STOP, 'ELWAY travel window ended')
    require(root.is_absolute() and root.resolve() == root and root.is_dir()
            and root.stat().st_uid == os.getuid() and not root.stat().st_mode & 0o077,
            'Private ELWAY archive required')
    attempts = sorted(root.glob('20*'))
    require(len(attempts) >= 2, 'Missing ELWAY history')
    folder = attempts[-1]
    report, capture = archive(folder)
    start = read(folder/'started.json')
    snap, games = capture['snapshot'], capture['games']
    observed = timestamp(snap['observed'])
    began = timestamp(start['start'])
    finished = timestamp(report['finished'])
    require(start['url'] == shadow.URL and start['authority'] == 'shadow-only'
            and re.fullmatch(re.escape(start['start'].replace(':','-')[:19]) + r'(?:\.\d+)?\+00-00-[a-f0-9]{32}', folder.name)
            and elway_due(now.timestamp())-60 <= began.timestamp()
            and began <= observed <= finished <= now
            and finished-began <= timedelta(minutes=10), 'Stale or invalid attempt')
    validated(folder, began.timestamp(), now.timestamp())
    book, imported = source(data, baseline)
    require('file_time' not in book and imported <= began and book['season'] == 2026, 'Invalid reference')
    previous = next((p for p in reversed(attempts[:-1]) if (p/'report.json').exists()), None)
    require(previous is not None, 'Missing previous capture')
    prior, old = archive(previous)
    prior_book = shadow.convert(old['snapshot'])
    require(prior['authority']=='shadow-only' and prior_book['updated_at']==prior['published']
            and old['snapshot']['observed']==prior['observed']
            and timestamp(prior['observed']) <= timestamp(prior['finished']) <= began,
            'Invalid predecessor')
    replay = shadow.compare(snap, games, book)
    replay.update(capture_sha256=report['capture_sha256'], baseline_sha256=baseline,
                  baseline_published=book['updated_at'], previous_capture=prior['capture_sha256'],
                  since_previous=shadow.compare(snap, games, prior_book)['status'],
                  finished=report['finished'])
    require(encode(report) == encode(replay), 'Shadow report differs from replay')
    candidate = shadow.convert(snap)
    rows = candidate['rows']
    require(snap['html'] and not any(g['conditional'] for g in rows), 'Conditional or absent table')
    header = 'WkHomeAvg.pts.Winprob.AwayAvg.pts.Winprob.HomespreadTotal(O/U)'
    body = ''.join(''.join(row) for row in snap['table'][1:])
    def compact(text):
        return re.sub(r'\s', '', text)
    marker = ''.join(snap['weeks']) + str(len(rows)) + 'games' + header + body + 'Note:'
    require(compact(snap['text']).count(compact(marker)) == 1, 'Visible table differs')
    current = shadow.schedule(data)
    def identities(schedule):
        return {(shadow.key(g), g['game_id'], g['neutral']) for g in schedule if g['season']==2026}
    require(len(games)==len(current)==48 and len(identities(current))==48
            and len({g['game_id'] for g in current})==len({shadow.key(g) for g in current})==48
            and identities(games)==identities(current), 'Official identity mismatch')
    shadow.compare(snap, current, book)
    upcoming = {shadow.key(g) for g in current if g['kickoff'] and timestamp(g['kickoff']) > now}
    if not upcoming:
        return None, None, False
    published = timestamp(candidate['updated_at'])
    # Compare every import since the pinned reference, including manual fallbacks.
    # Earlier legacy workbooks can have incompatible layouts.
    latest = timestamp(book['updated_at'])
    rejected = set()
    for failed in (data/'refreshes').glob('*/failed.json'):
        started = read(safe_path(data, failed.with_name('started.json').relative_to(data)))
        rejected.add(started.get('forecast_sha256'))
    for path in (data/'forecasts/sources').glob('*/receipt.json'):
        receipt = read(safe_path(data, path.relative_to(data)))
        at = timestamp(receipt['imported_at'])
        require(at <= now, 'Future import')
        if at < imported or path.parent.name == baseline:
            continue
        if path.parent.name in rejected:
            # Preparation archives bytes before parsing. A failed, never validated
            # workbook is not a publication watermark.
            verified = (data/'forecasts/verified').glob('*.json')
            if not any(read(v)['source']['source_sha256']==path.parent.name for v in verified):
                continue
        other, _ = source(data, path.parent.name)
        at = timestamp(other['updated_at'])
        if at == published:
            require(shadow.normalized(other)==shadow.normalized(candidate), 'Conflicting release')
        latest = max(latest, at)
    identity = dict(attempt=folder.name, report_sha256=digest(load(folder/'report.json')),
                    capture_sha256=report['capture_sha256'], published=report['published'],
                    observed=report['observed'], finished=report['finished'], baseline_sha256=baseline)
    require(read(folder/'report.json')==report, 'Report changed')
    return identity, snap, published > latest


@dataclass(frozen=True)
class Admission:
    state: Path
    identity: dict

    @property
    def claim(self):
        return self.state/('release-' + str(int(timestamp(self.identity['published']).timestamp())) + '.json')

    def prepare(self, workflow, attempt, activity):
        # Called inside the existing writer. No HTTP/file payload can construct this object.
        current, snap, newer = inspect(self.state, workflow.data)
        require(current == self.identity and newer, 'ELWAY selection changed')
        raw = shadow.workbook(snap)
        require(excel.parse(raw)==shadow.convert(snap), 'Workbook projection mismatch')
        proof = dict(current, forecast_sha256=digest(raw), activity_sha256=digest(activity),
                     refresh=attempt.name, rule='elway-all-weeks-v1')
        with self.claim.open('xb') as out:
            out.write(encode(proof))
            out.flush()
            os.fsync(out.fileno())
        return raw, 'ELWAY-receipt-' + current['capture_sha256'] + '.xlsx', proof


def workbook_is_current(data, raw):
    """Never automatically put an older inbox copy over a promoted release."""
    admitted = []
    for path in (data/'refreshes').glob('*/started.json'):
        attempt = read(safe_path(data, path.relative_to(data)))
        if 'elway_receipt' in attempt:
            admitted.append(timestamp(attempt['elway_receipt']['published']))
    if not admitted:
        return True
    candidate = excel.parse(raw)
    return timestamp(candidate['updated_at']) > max(admitted)


def inspect(state, data):
    config = state/'elway-auto.json'
    require(not config.stat().st_mode & 0o077 and config.stat().st_uid==os.getuid(), 'Private opt-in required')
    settings = read(config)
    require(set(settings)=={'archive','baseline_sha256'}, 'Incorrect ELWAY opt-in')
    return release(Path(settings['archive']), data, settings['baseline_sha256'], datetime.now(timezone.utc))


def tick(watch, generate):
    w = watch.w
    if datetime.now(timezone.utc).timestamp() >= TRAVEL_STOP:
        return 'Waiting', 'ELWAY admission ended February 2 CT · manual Excel available'
    identity, _, newer = inspect(watch.state, w.data)
    if identity is None:
        return 'Waiting', 'No dated upcoming regular-season games · playoff forecasts unsupported'
    selection = Admission(watch.state, identity)
    label = 'ELWAY ' + identity['published']
    if selection.claim.exists() or selection.claim.is_symlink():
        proof = read(selection.claim)
        require(re.fullmatch('[a-f0-9]{32}', proof['refresh']), 'Invalid refresh reference')
        folder = safe_path(w.data, 'refreshes/' + proof['refresh'])
        if any((folder/name).exists() for name in ('failed.json','partial.json')) or not (folder/'complete.json').exists():
            return 'Review', label + ' · interrupted or partial refresh, inspect before manual retry'
        started = read(folder/'started.json')
        require(started['elway_receipt']==proof and started['forecast_sha256']==proof['forecast_sha256']
                and proof['published']==identity['published'] and started['activity_sha256']==proof['activity_sha256']
                and not newer, 'Unverified admission')
        result = read(folder/'complete.json')
        if result['performance_errors'] or result['performance'].get('state')=='attention':
            return 'Review', label + ' · check weekly performance'
        return 'Watching', label + ' · already processed'
    if not newer:
        return 'Watching', label + ' · no newer publication'
    specs, actual = w.automatic_inputs(('activity',))
    activity = actual['activity']
    signature = (identity, activity['id'], activity['fingerprint'], activity['modified_ns'])
    if signature != watch.pending:
        watch.pending = signature
        return 'Settling', label + ' · confirming capture and activity'
    require(w.performance_config()['enabled'], 'Performance unavailable')
    generate(dict(specs, forecast=selection), automatic_inputs=actual)
    return 'Started', label + ' · verified All weeks receipt'
