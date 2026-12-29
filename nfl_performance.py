"""Explicitly initialized local weekly capture/scoring service. Not activated by import.

The existing UI does not call this service yet. All source acquisition uses the
existing bounded NFL transports. Reports replay saved evidence without network.
"""
from contextlib import contextmanager
from decimal import Decimal
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import fcntl
import io
import sys
from copy import deepcopy
import json
import nfl_forecast_import as base
import nfl_excel_import as excel
import nfl_forecast_time as timing
import nfl_schedule as schedule
import nfl_comparison_board as board
import retrieve_kalshi_nfl as kalshi
import nfl_performance_sources as sources

PROTOCOL = 'nfl-weekly-contract-value-v1'
SCHEMA = 'nfl-weekly-measurement-v1'
RULE_FILE = Path(__file__).parent / 'docs/NFL_MODEL_PERFORMANCE_PROTOCOL.md'
PARTIAL_RULE_FILE = Path(__file__).parent / 'docs/NFL_WEEK1_STARTING_COHORT.md'
GAME_PROTOCOL = 'nfl-game-kickoff-contract-value-v2'
GAME_RULE_FILE = RULE_FILE.with_name('NFL_MODEL_PERFORMANCE_PROTOCOL_V2.md')
D = Decimal


def instant(value):
    return kalshi.aware(value)


def canonical_time(value):
    return instant(value).astimezone(timezone.utc).isoformat()


class Performance:
    schedule_cache = None
    PAIR_SNAPSHOT_BYTES = 64 * 1024 * 1024

    def __init__(self, root, clock=kalshi.utc):
        self.root = Path(root)
        self.clock = clock
        if not (self.root / 'activation.json').exists():
            raise ValueError('Weekly performance is not initialized')
        self.activation = json.loads((self.root / 'activation.json').read_text())
        if self.activation['protocol'] != PROTOCOL or self.activation['protocol_digest'] != base.digest(RULE_FILE.read_bytes()):
            raise ValueError('Protocol identity differs from initialized store')
        if self.activation['schema'] != SCHEMA:
            raise ValueError('Unsupported performance schema')
        instant(self.activation['effective_at'])
        self.starting_cohort = self.validate_starting_cohort()

    def activate_game_cutoffs(self, season, week, authorization):
        """Pin a prospective transition to an already observed, unopened week."""
        schedule.scope(season, week)
        if not authorization or not authorization.strip():
            raise ValueError('Authorization reference required')
        with self.locked():
            events = self.events()
            if any(e['kind'] == 'game-cutoff-activation' for e in events):
                raise ValueError('Game cutoff protocol already activated')
            for e in events:
                p = e['payload']
                if e['kind'] == 'import' and (p['season'], p['week']) >= (season, week):
                    raise ValueError('Choose a week without an existing baseline import')
            schedules = [e for e in events if e['kind'] == 'schedule' and
                         (e['payload']['season'], e['payload']['week']) == (season, week)]
            if not schedules or self.decode(schedules[-1]).get('error'):
                raise ValueError('A valid preserved official schedule is required')
            report = self.report(season, week, self.clock())
            if not report['cutoff'] or report['population_status'] != 'observed':
                raise ValueError('Opening kickoff is unresolved')
            event = dict(first_season=season, first_week=week, authorization=authorization,
                         protocol=GAME_PROTOCOL, digest=base.digest(GAME_RULE_FILE.read_bytes()),
                         opening_kickoff=report['cutoff'], schedule_id=schedules[-1]['id'])
            return self.append('game-cutoff-activation', event)

    @classmethod
    def initialize(cls, root, authorization, clock=kalshi.utc, partial_week1_schedule=None):
        """Called only as an explicit, separately authorized commissioning action."""
        if not isinstance(authorization, str) or not authorization.strip():
            raise ValueError('Explicit commissioning authorization reference required')
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        if list(root.iterdir()):
            raise ValueError('Initialize an empty store; never replace activation')
        activation = dict(schema=SCHEMA, protocol=PROTOCOL,
            protocol_digest=base.digest(RULE_FILE.read_bytes()), effective_at=clock(), authorization=authorization)
        if partial_week1_schedule is not None:
            receipt = schedule.replay(partial_week1_schedule)
            cls.starting_members(receipt, activation['effective_at'], (Path(partial_week1_schedule) / 'source.html').read_bytes())
            files = {}
            for name in ('receipt.json', 'started.json', 'source.html'):
                raw = (Path(partial_week1_schedule) / name).read_bytes()
                key = base.digest(raw)
                base.write_once(root / 'blobs' / key, raw)
                files[name] = key
            activation['starting_cohort'] = dict(rule_digest=base.digest(PARTIAL_RULE_FILE.read_bytes()), files=files)
        base.write_once(root / 'activation.json', base.encode(activation))
        return cls(root, clock)

    @staticmethod
    def starting_members(receipt, effective_at, raw):
        """A single owner-approved 2026 Week 1 exception, never a rolling population."""
        if receipt['season'] != 2026 or receipt['week'] != 1:
            raise ValueError('Starting cohort requires official 2026 Week 1')
        if instant(receipt['completed_at']) > instant(effective_at):
            raise ValueError('Cohort schedule received after activation')
        rows = receipt['rows']
        if len(rows) != 16 or len({g['game_id'] for g in rows}) != 16 or len({t for g in rows for t in (g['home'], g['away'])}) != 32:
            raise ValueError('Starting cohort requires all 16 unique official games')
        if any(not g['kickoff'] for g in rows):
            raise ValueError('Starting cohort requires confirmed game times')
        excluded = [g for g in rows if instant(g['kickoff']) <= instant(effective_at)]
        if {(g['home'], g['away']) for g in excluded} != {('SEA', 'NE'), ('LAR', 'SF')}:
            raise ValueError('Only NE at SEA and SF at LAR may precede starting-cohort activation')
        included = [g for g in rows if g not in excluded]
        if len(included) != 14 or any(g['status'] != 'SCHEDULED' for g in included):
            raise ValueError('Starting cohort requires 14 unstarted scheduled games')
        outcomes = sources.outcomes(raw, 2026, 1)
        summaries = {g['id']: g.get('summary') or {} for g in sources.weekly_games(raw, 2026, 1)}
        for g in included:
            summary = summaries[g['game_id']]
            # SCHEDULED can coexist with a live summary; missing startTime is not proof of pregame.
            if summary.get('phase') is not None or summary.get('quarter') is not None:
                raise ValueError('Starting cohort requires pregame evidence; summary phase or quarter is present')
            outcome = outcomes[g['game_id']]
            if outcome['state'] != 'awaiting-outcome' or (outcome.get('start') and instant(outcome['start']) <= instant(effective_at)):
                raise ValueError('Starting cohort contains already-started or unresolved game')
        return dict(included={g['game_id'] for g in included},
                    cutoff=min(instant(g['kickoff']) for g in included))

    def validate_starting_cohort(self):
        config = self.activation.get('starting_cohort')
        if config is None:
            return None
        if config['rule_digest'] != base.digest(PARTIAL_RULE_FILE.read_bytes()):
            raise ValueError('Starting-cohort rule identity differs')
        with self.bundle(config['files']) as folder:
            receipt = schedule.replay(folder)
            outcomes = sources.outcomes((folder / 'source.html').read_bytes(), 2026, 1)
            members = self.starting_members(receipt, self.activation['effective_at'], (folder / 'source.html').read_bytes())
            return dict(members, receipt=receipt, outcomes=outcomes)

    @contextmanager
    def locked(self):
        with (self.root / '.lock').open('a') as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError('A performance operation is already running') from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def blob(self, raw):
        key = base.digest(raw)
        base.write_once(self.root / 'blobs' / key, raw)
        return key

    def raw(self, key):
        if not isinstance(key, str) or len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
            raise ValueError('Invalid blob identity')
        raw = (self.root / 'blobs' / key).read_bytes()
        if base.digest(raw) != key:
            raise ValueError('Source digest mismatch')
        return raw

    def events(self):
        events = []
        previous = base.digest(base.encode(self.activation))
        for index, path in enumerate(sorted((self.root / 'events').glob('*.json')), 1):
            event = json.loads(path.read_text())
            identity = event.pop('id')
            if path.name != f'{index:06d}.json' or event['previous'] != previous or base.digest(base.encode(event)) != identity:
                raise ValueError('Event history integrity failure')
            if instant(event['at']) < instant(events[-1]['at'] if events else self.activation['effective_at']):
                raise ValueError('Event chronology failure')
            events.append(dict(event, id=identity))
            previous = identity
        return events

    def append(self, kind, payload):
        events = self.events()
        at = self.clock()
        if instant(at) < instant(events[-1]['at'] if events else self.activation['effective_at']):
            raise ValueError('Clock moved backwards')
        if kind == 'game-cutoff-activation' and instant(at) >= instant(payload['opening_kickoff']):
            raise ValueError('First game has already started')
        event = dict(kind=kind, at=at, payload=payload,
                     previous=events[-1]['id'] if events else base.digest(base.encode(self.activation)))
        event['id'] = base.digest(base.encode(event))
        base.write_once(self.root / 'events' / f'{len(events)+1:06d}.json', base.encode(event))
        return event

    def archive(self, folder):
        return {p.name: self.blob(p.read_bytes()) for p in sorted(Path(folder).iterdir()) if p.is_file()}

    @contextmanager
    def bundle(self, refs):
        with TemporaryDirectory() as tmp:
            for name, key in refs.items():
                if Path(name).name != name:
                    raise ValueError('Invalid bundle filename')
                (Path(tmp) / name).write_bytes(self.raw(key))
            yield Path(tmp)

    MARKET_BUNDLE_BYTES = 64 * 1024 * 1024

    @contextmanager
    def market_bundle(self, refs):
        """Optional bounded byte view; exceptional bundles keep host semantics."""
        fixed = {'started.json', 'summary.json', 'complete.json'}
        admitted = type(refs) is dict and 3 <= len(refs) <= 281
        if admitted:
            pairs, remainder = divmod(len(refs) - 3, 2)
            expected = fixed | {f'response-{i:03d}.{suffix}'
                                for i in range(1, pairs + 1)
                                for suffix in ('json', 'body')}
            admitted = not remainder and refs.keys() == expected
        # Hints only select the optimization. Actual reads always hash the bytes.
        if admitted:
            try:
                admitted = all(type(k) is str and len(k) == 64 and
                               all(c in '0123456789abcdef' for c in k)
                               for k in refs.values())
                estimate = sys.getsizeof(refs) + sum(
                    sys.getsizeof(name) + sys.getsizeof(b'') +
                    (self.root / 'blobs' / key).stat().st_size
                    for name, key in refs.items()) if admitted else 0
                admitted = admitted and estimate <= self.MARKET_BUNDLE_BYTES
            except OSError:
                admitted = False
        if admitted:
            files = {}
            size = sys.getsizeof(refs)
            for name, key in refs.items():
                raw = self.raw(key)
                size += sys.getsizeof(name) + sys.getsizeof(raw)
                if size > self.MARKET_BUNDLE_BYTES:
                    files.clear()
                    del raw
                    admitted = False
                    break
                files[name] = raw
            if admitted:
                read_text = lambda name: kalshi._memory_text(files, name)
                yield read_text, lambda: kalshi._replay(read_text, lambda name: kalshi._memory_raw(files, name))
                return
        with self.bundle(refs) as folder:
            yield lambda name: (folder / name).read_text(), lambda: kalshi.replay(folder)

    def parsed(self, function, *args, **kwargs):
        """Pure decoding hook; the normal operational engine does not cache."""
        return function(*args, **kwargs)

    def decode(self, event, *, outcome_rule=sources.LEGACY_OUTCOME_RULE):
        p = event['payload']
        if event['kind'] == 'import':
            raw = self.raw(p['raw'])
            try:
                value = self.parsed(excel.parse,raw,p.get('file_time'))
                if value.get('file_time'):
                    timing.validate(value['file_time'],raw,p['received_at'])
                rows = [{k: v for k, v in r.items() if k != 'excel_row'} for r in value['rows'] if r['week'] == p['week']]
                if value['season'] != p['season'] or not rows or any(r['conditional'] for r in rows):
                    raise ValueError('Missing, conditional or wrong-season target week')
                if instant(value['updated_at']) > instant(p['received_at']) or instant(p['received_at']) > instant(event['at']):
                    raise ValueError('Workbook chronology mismatch')
                rows.sort(key=lambda r: (r['home'], r['away']))
                material = dict(source='ELWAY', season=p['season'], week=p['week'],
                                updated_at=canonical_time(value['updated_at']), rows=rows)
                if value.get('file_time'):
                    # First content-identical proxy candidate retains its time in
                    # selection; copies/resaves cannot reset research acquisition.
                    identity = dict(source='ELWAY',season=p['season'],week=p['week'],rows=rows,
                                    time_basis=timing.RULE,rule_digest=value['file_time']['rule_digest'])
                    return dict(material,time_basis=timing.RULE,file_time=value['file_time'],
                                published_at=None,semantic=base.digest(base.encode(identity)),error=None)
                return dict(material, semantic=base.digest(base.encode(material)), error=None)
            except Exception as exc:
                return dict(error=type(exc).__name__ + ': ' + str(exc))
        if event['kind'] == 'schedule':
            refs = p['files']
            if set(refs) == {'receipt.json', 'source.html', 'started.json'}:
                # Re-read and verify every blob, even on a parser cache hit.
                files = {name: self.raw(key) for name, key in refs.items()}
                return self._schedule_bytes(event, files, outcome_rule)
            # Extra or missing members retain the original filesystem checks.
            with self.bundle(p['files']) as folder:
                r = json.loads((folder / 'receipt.json').read_text())
                raw = (folder / 'source.html').read_bytes()
                if base.digest(raw) != r['raw_sha256'] or r['season'] != p['season'] or r['week'] != p['week']:
                    raise ValueError('Schedule identity mismatch')
                if not instant(r['started_at']) <= instant(r['completed_at']) <= instant(event['at']):
                    raise ValueError('Schedule chronology mismatch')
                if r.get('error'):
                    return dict(error=r['error'])
                schedule.replay(folder, parse_rows=lambda *args:self.parsed(schedule.parse,*args))
                return dict(r, outcomes=self.parsed(sources.outcomes,raw, p['season'], p['week'], outcome_rule=outcome_rule))
        if event['kind'] == 'market':
            with self.market_bundle(p['files']) as (read_text, replay):
                r = replay()
                if not instant(r['run_started_at']) <= instant(r['run_completed_at']) <= instant(event['at']):
                    raise ValueError('Market chronology mismatch')
                records = json.loads(read_text('complete.json'))['requests']
                markets = []
                for rec in records:
                    if rec['purpose'] == 'catalog' and rec['status'] == 200 and not rec['error']:
                        markets.extend(json.loads(read_text(f"response-{rec['sequence']:03d}.body"))['markets'])
                return dict(r, markets=markets)
        return p

    def _schedule_bytes(self, event, files, outcome_rule):
        """Replay one verified canonical bundle without a temporary directory."""
        p = event['payload']
        metadata = files['receipt.json']
        raw = files['source.html']
        # Preserve Path.read_text defaults for the original receipt check.
        with io.TextIOWrapper(io.BytesIO(metadata)) as stream:
            receipt = json.load(stream)
        if (p['files']['source.html'] != receipt['raw_sha256']
                or receipt['season'] != p['season'] or receipt['week'] != p['week']):
            raise ValueError('Schedule identity mismatch')
        if not instant(receipt['started_at']) <= instant(receipt['completed_at']) <= instant(event['at']):
            raise ValueError('Schedule chronology mismatch')
        if receipt.get('error'):
            return dict(error=receipt['error'])

        games = None

        def parse_rows(source, season, week):
            nonlocal games
            parser = self.schedule_cache.parse if self.schedule_cache else sources.schedule_inputs
            rows, games = self.parsed(parser, source, season, week)
            return rows

        schedule.replay_bytes(metadata, raw, read_started=lambda: files['started.json'],
                              parse_rows=parse_rows)
        results = sources.outcomes_from_games(games, outcome_rule=outcome_rule)
        return dict(receipt, outcomes=results)

    def _schedule(self, season, week, transport):
        with TemporaryDirectory() as tmp:
            folder, _ = schedule.capture(tmp, season, week, transport=transport, clock=self.clock)
            return self.append('schedule', dict(season=season, week=week, files=self.archive(folder)))

    def record_schedule_capture(self, folder, season, week):
        """Attach a just-captured operational schedule as outcome evidence.

        No old forecast or price enrollment is performed by this operation.
        Raw receipts retain their original request times.
        """
        schedule.scope(season, week)
        with self.locked():
            files=self.archive(folder)
            probe=dict(kind='schedule',at=self.clock(),payload=dict(season=season,week=week,files=files))
            self.decode(probe)
            return self.append('schedule',probe['payload'])

    def observe_results(self, season, week, transport=schedule.fetch):
        schedule.scope(season, week)
        with self.locked():
            return self._schedule(season, week, transport)

    def refresh(self, raw, name, season, week, *, retry=False, file_time=None,
                schedule_transport=schedule.fetch, market_transport=kalshi.public_get):
        """New import captures once; explicit retries never overwrite successes.

        No production caller is installed in this slice. Injectable transports
        allow the full lifecycle to be tested without provider access.
        """
        schedule.scope(season, week)
        with self.locked():
            received = self.clock()
            payload = dict(raw=self.blob(raw), name=Path(name).name, received_at=received,
                           season=season, week=week)
            if file_time is not None:
                payload['file_time'] = file_time
            # Record the validation boundary after parsing. The quote request follows it.
            forecast = self.decode(dict(kind='import', at=self.clock(), payload=payload))
            event = self.append('import', payload)
            if forecast['error']:
                return self.append('rejected', dict(import_id=event['id'], season=season, week=week, error=forecast['error']))
            old = [e for e in self.events() if e['kind'] == 'import' and e['id'] != event['id'] and
                   e['payload']['season'] == season and e['payload']['week'] == week and
                   self.decode(e).get('semantic') == forecast['semantic']]
            if old and not retry:
                return self.append('duplicate', dict(import_id=event['id'], original_id=old[0]['id']))
            if retry and not old:
                raise ValueError('Retry requires an existing forecast import')
            # Record the attempt before IO; interrupted/failed attempts stay visible.
            attempt = self.append('attempt', dict(import_id=event['id'], retry=retry,
                semantic=forecast['semantic'], season=season, week=week))
            s_event = self._schedule(season, week, schedule_transport)
            s = self.decode(s_event)
            if s.get('error'):
                return self.append('failed', dict(attempt_id=attempt['id'], season=season, week=week, error=s['error']))
            current = self.report(season, week, self.clock())
            if current['cutoff'] is None or instant(self.clock()) >= instant(current['cutoff']):
                return self.append('failed', dict(attempt_id=attempt['id'], season=season, week=week, error='Weekly cutoff unknown or passed'))
            capture_games = s['rows']
            capture_options = {}
            if current['protocol'] == GAME_PROTOCOL:
                now = instant(self.clock())
                eligible = {r['game_id'] for r in current['games'] if r['cutoff'] and
                            now < instant(r['cutoff']) and r['forecast_identity'] == forecast['semantic'] and
                            (not retry or not r['kalshi'])}
                capture_games = [g for g in capture_games if g['game_id'] in eligible]
                if not capture_games:
                    return self.append('failed', dict(attempt_id=attempt['id'], season=season, week=week,
                                                      error='No eligible game needs a comparison'))
                targets = {(g['home'], g['away'], instant(g['kickoff']).astimezone(board.NY).date().isoformat()):
                           instant(next(r['cutoff'] for r in current['games'] if r['game_id'] == g['game_id']))
                           for g in capture_games}
                def eligible_market(market):
                    try:
                        teams, home, date = board.strict_market(market, board.MATCHING_VERSION)
                    except (ValueError, KeyError, TypeError):
                        return False
                    away = teams - {home}
                    if len(away) != 1:
                        return False
                    deadline = targets.get((home, next(iter(away)), date))
                    return deadline is not None and instant(self.clock()) < deadline
                capture_options['include_market'] = eligible_market
            dates = [instant(g['kickoff']).astimezone(board.NY).date().isoformat() for g in capture_games]
            with TemporaryDirectory() as tmp:
                folder, _ = kalshi.capture(tmp, min(dates), max(dates), transport=market_transport, clock=self.clock, **capture_options)
                return self.append('market', dict(attempt_id=attempt['id'], import_id=event['id'],
                    schedule_id=s_event['id'], retry=retry, season=season, week=week, files=self.archive(folder)))

    def completed_weeks(self, boundary):
        """Operational fetch suppression from freshly verified retained final results.

        No report, permanent flag or calendar assumption grants completion. This
        does not authorize capture/scoring and does not change report replay.
        """
        at = instant(boundary)
        if at > instant(self.clock()):
            raise ValueError('Analysis boundary is in the future')
        if at < instant(self.activation['effective_at']):
            raise ValueError('Boundary precedes activation')
        events = [e for e in self.events() if instant(e['at']) <= at]
        # Validate all referenced material, including unselected/off-week sources.
        values = {e['id']: self.decode(e, outcome_rule=sources.OVERTIME_OUTCOME_RULE) for e in events}
        histories = {}
        cohort = self.validate_starting_cohort()
        if cohort:
            histories[(2026, 1)] = [(self.activation['effective_at'],
                                    dict(cohort['receipt'], outcomes=cohort['outcomes']))]
        for e in events:
            if e['kind'] == 'schedule':
                p = e['payload']
                schedule.scope(p['season'], p['week'])
                histories.setdefault((p['season'], p['week']), []).append((e['at'], values[e['id']]))
        complete = set()
        for key, history in histories.items():
            identities = {}
            slots = {}
            conflict = False
            for _, observation in history:
                if observation.get('error'):
                    continue
                for game in observation['rows']:
                    gid = game['game_id']
                    identity = (game['home'], game['away'], game['neutral'])
                    slot = identity[:2]
                    if gid in identities and identities[gid] != identity:
                        conflict = True
                    if slot in slots and slots[slot] != gid:
                        conflict = True
                    identities[gid] = identity
                    slots[slot] = gid
            archived_at, latest = history[-1]
            if latest.get('error') or conflict or not identities:
                continue
            # A removed, postponed or unresolved game must not disappear from the
            # population simply because a later response lists fewer games.
            if {g['game_id'] for g in latest['rows']} != set(identities):
                continue
            # Attaching a capture later must not move its response observation time.
            received_at = instant(latest['completed_at'])
            finished = True
            for game in latest['rows']:
                outcome = latest['outcomes'].get(game['game_id'], {})
                if not game['kickoff'] or outcome.get('state') != 'final':
                    finished = False
                    break
                latest_start = max(instant(game['kickoff']), instant(outcome['start'])) if outcome.get('start') else instant(game['kickoff'])
                if not latest_start < received_at <= instant(archived_at) <= at:
                    finished = False
                    break
            if finished:
                complete.add(key)
        return frozenset(complete)

    def report(self, season, week, boundary, *, source_boundary=None, outcome_rule=sources.OVERTIME_OUTCOME_RULE,
               matching_version=sources.board.MATCHING_VERSION):
        """Pure saved-source replay. No writes, no network, no inferred holdings."""
        if outcome_rule not in (sources.LEGACY_OUTCOME_RULE, sources.OVERTIME_OUTCOME_RULE):
            raise ValueError('Unsupported weekly outcome rule')
        if matching_version not in (None, sources.board.MATCHING_VERSION):
            raise ValueError('Unsupported weekly matching version')
        schedule.scope(season, week)
        at = instant(boundary)
        if at > instant(self.clock()):
            raise ValueError('Analysis boundary is in the future')
        if at < instant(self.activation['effective_at']):
            raise ValueError('Boundary precedes activation')
        inputs = self._report_inputs(season, week, at, source_boundary, outcome_rule)
        activation = deepcopy(self.activation)
        result = self._report_projection(season, week, boundary, outcome_rule, matching_version, inputs, activation)
        if matching_version is not None:
            if self._pair_admitted(inputs, activation):
                legacy = self._report_projection(season, week, boundary, outcome_rule, None, inputs, activation)
            else:
                # Ordinary second pass, not a restart/third preparation.
                legacy = self.report(season, week, boundary,
                    source_boundary=result['source_boundary'] or '', outcome_rule=outcome_rule,
                    matching_version=None)
            result['legacy_interpretation_id'] = legacy['report_id']
            del legacy
            result.pop('report_id')
            result['report_id'] = base.digest(base.encode(result))
        return deepcopy(result)

    def _pair_admitted(self, inputs, activation):
        """Bound sharing of already required inputs, with no extra evidence copy.

        Count aliases repeatedly (conservative), stop at cap/depth/unsupported
        values, and never classify a valid source as invalid for cache capacity.
        """
        remaining = self.PAIR_SNAPSHOT_BYTES
        if type(remaining) is not int or remaining <= 0:
            return False

        def account(value, depth=0):
            nonlocal remaining
            if depth > 64:
                return False
            remaining -= sys.getsizeof(value)
            if remaining < 0:
                return False
            kind = type(value)
            if kind is dict:
                for key, item in value.items():
                    if not account(key, depth + 1) or not account(item, depth + 1):
                        return False
            elif kind in (list, tuple, set, frozenset):
                for item in value:
                    if not account(item, depth + 1):
                        return False
            elif kind is datetime:
                remaining -= sys.getsizeof(value.tzinfo)
            elif kind not in (str, int, float, bool, type(None)):
                return False
            return remaining >= 0

        try:
            return account(inputs) and account(activation)
        except RecursionError:
            # Accounting is optional. Actual parser/projection errors are not.
            return False

    def _report_inputs(self, season, week, at, source_boundary, outcome_rule):
        all_events = self.events()
        if source_boundary == '':
            all_events = []
        elif source_boundary is not None:
            tips = [i for i, e in enumerate(all_events) if e['id'] == source_boundary]
            if len(tips) != 1:
                raise ValueError('Missing report source boundary')
            all_events = all_events[:tips[0]+1]
        events = [e for e in all_events if instant(e['at']) <= at]
        # Validate sources even when not selected; never trust persisted derivations.
        values = {e['id']: self.decode(e, outcome_rule=outcome_rule) for e in events}
        cohort = self.validate_starting_cohort() if (season, week) == (2026, 1) else None
        return events, values, cohort

    def _report_projection(self, season, week, boundary, outcome_rule, matching_version, inputs, activation):
        """Derive one matching interpretation from caller-owned validated inputs."""
        events, values, cohort = inputs
        at = instant(boundary)
        # Week 1 adds a synthetic seed locally, never to the shared input map.
        values = dict(values)
        scoped = [e for e in events if e['payload'].get('season') == season and e['payload'].get('week') == week]
        schedules = [e for e in scoped if e['kind'] == 'schedule' and not values[e['id']].get('error')]
        if cohort and instant(activation['effective_at']) <= at:
            eid = base.digest(base.encode(activation))
            seed = dict(id=eid, at=activation['effective_at'])
            values[eid] = dict(cohort['receipt'], outcomes=cohort['outcomes'])
            schedules = [seed] + schedules
        transition = next((e for e in events if e['kind'] == 'game-cutoff-activation'), None)
        per_game = False
        if transition:
            rule = transition['payload']
            if rule['protocol'] != GAME_PROTOCOL or rule['digest'] != base.digest(GAME_RULE_FILE.read_bytes()):
                raise ValueError('Game cutoff protocol identity differs')
            per_game = (season, week) >= (rule['first_season'], rule['first_week'])
        deadlines = {}
        cutoff = cohort['cutoff'] if cohort else None
        games = {}
        outcomes = {}
        blocked = False
        active_ids = set()
        slots = {}
        conflicts = set()
        for e in schedules:
            s = values[e['id']]
            cutoff_rows = [g for g in s['rows'] if not cohort or g['game_id'] in cohort['included']]
            starts = [instant(g['kickoff']) for g in cutoff_rows if g['kickoff']]
            unknown = len(starts) != len(cutoff_rows) or bool(cohort and {g['game_id'] for g in cutoff_rows} != cohort['included'])
            proposed = min(starts) if starts else None
            # Only move an open window; once its deadline passes it never reopens.
            if cutoff is None:
                cutoff = proposed
            elif proposed is not None:
                cutoff = min(cutoff, proposed) if instant(e['at']) >= cutoff else proposed
            blocked = unknown
            active_ids = {g['game_id'] for g in s['rows']}
            for g in s['rows']:
                if per_game:
                    self._update_game_deadline(deadlines, g, s['outcomes'].get(g['game_id'], {}), e['at'])
                slot = (g['home'], g['away'])
                if slot in slots and slots[slot] != g['game_id']:
                    conflicts.update((slots[slot], g['game_id']))
                slots[slot] = g['game_id']
                previous = games.get(g['game_id'])
                if previous and (previous.get('identity_conflict') or (previous['home'], previous['away']) != (g['home'], g['away'])):
                    g = dict(g, identity_conflict=True)
                games[g['game_id']] = g
            for key, outcome in s['outcomes'].items():
                outcomes[key] = dict(outcome, observed_at=e['at'], source_id=e['id'])
                if outcome.get('start') and cutoff and (not cohort or key in cohort['included']):
                    cutoff = min(cutoff, instant(outcome['start']))
        effective_cutoff = None if blocked else cutoff
        def evaluate(group, deadline, known_schedules):
            return self._evaluate_games(group, deadline, known_schedules, values, scoped, cohort,
                                        outcomes, active_ids, conflicts, at, matching_version, per_game)

        if per_game:
            rows = []
            all_attempts = {}
            for gid, game in sorted(games.items()):
                deadline = deadlines.get(gid) if game['kickoff'] and gid in active_ids else None
                known = [e for e in schedules if any(g['game_id'] == gid and g['kickoff']
                         for g in values[e['id']]['rows'])]
                part, _, _, _, game_attempts = evaluate({gid: game}, deadline, known)
                rows.extend(part)
                all_attempts.update((a['id'], a) for a in game_attempts)
            attempts = list(all_attempts.values())
            selected = selected_value = selection_issue = None
            effective_cutoff = max((instant(r['cutoff']) for r in rows if r['cutoff']), default=None)
        else:
            rows, selected, selected_value, selection_issue, attempts = evaluate(games, effective_cutoff, schedules)
        scored = [r['scores'] for r in rows if r['state'] == 'scored']
        means = {k: str(sum(D(r[k]) for r in scored)/len(scored)) if scored else None
                 for k in ('elway_error', 'kalshi_error', 'difference')}
        coverage = {s: sum(r['state'] == s for r in rows) for s in sorted({r['state'] for r in rows})}
        result = dict(schema=SCHEMA, protocol=PROTOCOL, activation=activation, season=season, week=week,
            boundary=boundary, source_boundary=events[-1]['id'] if events else None,
            cutoff=effective_cutoff.isoformat() if effective_cutoff else None,
            frozen=bool(effective_cutoff and at >= effective_cutoff), population=len(rows), paired_games=len(scored),
            population_status='unavailable' if not schedules else 'identity-conflict' if conflicts else 'observed',
            selected_imported_at=selected['payload']['received_at'] if selected else None,
            selected_validated_at=selected['at'] if selected else None,
            selected_import=selected['id'] if selected else None, selected_forecast=selected_value,
            selection_issue=selection_issue, attempts=attempts, coverage=coverage, means=means, games=rows,
            diagnostics=[dict(id=e['id'], kind=e['kind'], error=values[e['id']].get('error')) for e in scoped
                         if values[e['id']].get('error')])
        if per_game:
            result.update(protocol=GAME_PROTOCOL, protocol_transition=transition['id'],
                          first_week=rule['first_week'], first_season=rule['first_season'],
                          open_games=sum(bool(r['cutoff']) and at < instant(r['cutoff']) for r in rows),
                          unresolved_games=sum(r['cutoff'] is None for r in rows))
        if cohort:
            result['starting_cohort'] = dict(label='Partial Week 1 — 14 of 16 games',
                included_game_ids=sorted(cohort['included']), eligible_population=14,
                official_population=16, fixed_at=activation['effective_at'])
        if outcome_rule != sources.LEGACY_OUTCOME_RULE:
            result['outcome_rule'] = outcome_rule
        if matching_version is not None:
            result['matching_version'] = matching_version
        result['report_id'] = base.digest(base.encode(result))
        return result

    @staticmethod
    def _update_game_deadline(deadlines, game, outcome, observed_at):
        gid = game['game_id']
        observed = instant(observed_at)
        previous = deadlines.get(gid)
        deadline = instant(game['kickoff']) if game['kickoff'] else None
        if previous and observed >= previous:
            deadline = min(previous, deadline or previous)
        if outcome.get('start'):
            actual = instant(outcome['start'])
            deadline = min(deadline or actual, actual)
        if outcome.get('state') == 'final' or game['status'] in ('FINAL', 'COMPLETED', 'FINAL_OVERTIME'):
            deadline = min(deadline or observed, observed)
        if deadline:
            deadlines[gid] = deadline

    def _evaluate_games(self, games, effective_cutoff, schedules, values, scoped, cohort,
                        outcomes, active_ids, conflicts, at, matching_version, per_game):
        imports = []
        eligible_imports = []
        proxy_identities = set()
        for e in scoped:
            if e['kind'] != 'import' or values[e['id']].get('error') or not effective_cutoff:
                continue
            if instant(e['at']) >= effective_cutoff or instant(self.activation['effective_at']) >= effective_cutoff:
                continue
            # A schedule observed before cutoff is required, never retrospectively supplied.
            known = [s for s in schedules if instant(s['at']) < effective_cutoff]
            if not known:
                continue
            eligible_imports.append(e)
            value = values[e['id']]
            if value.get('time_basis') == timing.RULE:
                if value['semantic'] in proxy_identities:
                    continue
                proxy_identities.add(value['semantic'])
            imports.append(e)
        selected = None
        selection_issue = None
        if imports:
            newest = max(instant(values[e['id']]['updated_at']) for e in imports)
            candidates = [e for e in imports if instant(values[e['id']]['updated_at']) == newest]
            identities = {values[e['id']]['semantic'] for e in candidates}
            if len(identities) != 1:
                selection_issue = ('Conflicting forecasts at newest effective time (includes file-creation proxy)' if any(values[e['id']].get('time_basis') for e in candidates) else 'Conflicting forecasts at newest publication time')
            else:
                selected = candidates[0]
        selected_value = values[selected['id']] if selected else None
        captures = {}
        quote_issues = {}
        attempts = []
        if selected:
            family = {e['id'] for e in eligible_imports if values[e['id']]['semantic'] == selected_value['semantic']}
            valid_attempts = {e['id']: e for e in scoped if e['kind'] == 'attempt' and e['payload']['import_id'] in family}
            for attempt_event in valid_attempts.values():
                terminals = [e for e in scoped if e['kind'] in ('market', 'failed') and e['payload'].get('attempt_id') == attempt_event['id']]
                state = 'interrupted-or-in-progress'
                error = None
                if terminals:
                    terminal = terminals[-1]
                    error = values[terminal['id']].get('error') or values[terminal['id']].get('issue')
                    state = 'failed' if terminal['kind'] == 'failed' else values[terminal['id']]['state']
                attempts.append(dict(id=attempt_event['id'], at=attempt_event['at'],
                                     retry=attempt_event['payload']['retry'], state=state, error=error))
            for e in scoped:
                if e['kind'] != 'market' or e['payload']['attempt_id'] not in valid_attempts:
                    continue
                p, market = e['payload'], values[e['id']]
                attempt = valid_attempts[p['attempt_id']]
                if p['import_id'] != attempt['payload']['import_id'] or p['retry'] != attempt['payload']['retry']:
                    raise ValueError('Attempt linkage mismatch')
                s_event = next((s for s in schedules if s['id'] == p['schedule_id']), None)
                if not s_event or instant(s_event['at']) >= effective_cutoff:
                    continue
                if not instant(attempt['at']) <= instant(s_event['at']) <= instant(market['run_started_at']):
                    raise ValueError('Capture does not follow import and schedule')
                for g in values[s_event['id']]['rows']:
                    gid = g['game_id']
                    if gid not in games or (per_game and not g['kickoff']):
                        continue
                    if cohort and gid not in cohort['included']:
                        continue
                    if gid in captures:
                        continue
                    try:
                        quote = sources.midpoint(g, market, market['markets'], matching_version=matching_version)
                        if not instant(market['run_started_at']) <= instant(quote['metadata_received_at']) <= instant(quote['started_at']) <= instant(quote['received_at']) < effective_cutoff:
                            raise ValueError('Quote outside weekly cutoff')
                        captures[gid] = dict(quote, source_id=e['id'], retry=p['retry'], game=g)
                    except (ValueError, KeyError, TypeError) as exc:
                        quote_issues.setdefault(gid, []).append(str(exc))
                        continue
        rows = []
        forecast_rows = {(r['home'], r['away']): r for r in selected_value['rows']} if selected else {}
        for gid, game in sorted(games.items()):
            row = dict(game_id=gid, home=game['home'], away=game['away'], state='missing-capture', issues=[],
                       elway=None, kalshi=None, outcome=outcomes.get(gid), scores=None)
            if cohort and gid not in cohort['included']:
                row.update(state='excluded-starting-cohort', issues=['Outside fixed 14-game starting cohort'])
                rows.append(row)
                continue
            f, q = forecast_rows.get((game['home'], game['away'])), captures.get(gid)
            if not selected:
                row['issues'].append(selection_issue or 'No qualifying weekly baseline')
            if not f:
                row['issues'].append('Missing forecast')
            if not q:
                row['issues'].append('Missing qualifying home YES quote')
                row['issues'].extend(quote_issues.get(gid, []))
            if effective_cutoff is None:
                row['issues'].append('Unknown weekly cutoff')
            if f and q:
                row['elway'] = board.payout_range(f['home_win'], f['away_win'])
                row['kalshi'] = q
                if gid not in active_ids or gid in conflicts or game.get('identity_conflict') or f['neutral'] != game['neutral'] or q['game']['kickoff'] != game['kickoff'] or q['game']['neutral'] != game['neutral']:
                    row.update(state='excluded', issues=['Schedule identity, time or neutral-site changed'])
                elif game['status'] not in ('SCHEDULED', 'FINAL', 'FINAL_OVERTIME', 'COMPLETED'):
                    row.update(state='excluded', issues=['Unsupported schedule status'])
                elif at < effective_cutoff:
                    row['state'] = 'candidate'
                else:
                    outcome = outcomes.get(gid)
                    row['state'] = outcome['state'] if outcome else 'awaiting-outcome'
                    if outcome and outcome['state'] == 'final':
                        if instant(outcome['observed_at']) <= instant(game['kickoff']):
                            row.update(state='unresolved-outcome', issues=['Final observation before kickoff'])
                        else:
                            row['state'] = 'scored'
                            row['scores'] = sources.error_scores(row['elway']['central'], q['value'], outcome['payout'])
            if per_game:
                row.update(cutoff=effective_cutoff.isoformat() if effective_cutoff else None,
                           selected_import=selected['id'] if selected else None,
                           selected_imported_at=selected['payload']['received_at'] if selected else None,
                           forecast_identity=selected_value['semantic'] if selected else None,
                           forecast_time=selected_value['updated_at'] if selected else None,
                           time_basis=selected_value.get('time_basis') if selected else None)
                if effective_cutoff is None:
                    row.update(state='unresolved-cutoff', issues=['Game kickoff unresolved'])
                elif not selected and at < effective_cutoff and not selection_issue:
                    row['state'] = 'awaiting-capture'
                elif not selected and at >= effective_cutoff and not selection_issue:
                    row['state'] = 'missed-baseline'
                row['issues'] = [issue.replace('weekly cutoff', 'game cutoff').replace('weekly baseline', 'game baseline') for issue in row['issues']]
            rows.append(row)
        return rows, selected, selected_value, selection_issue, attempts

    def save_report(self, season, week, boundary):
        with self.locked():
            result = self.report(season, week, boundary)
            base.write_once(self.root / 'reports' / (result['report_id'] + '.json'), base.encode(result))
            return result

    def replay_report(self, path):
        saved = json.loads(Path(path).read_text())
        derived = self.report(saved['season'], saved['week'], saved['boundary'], source_boundary=saved['source_boundary'] or '',
                              outcome_rule=saved.get('outcome_rule', sources.LEGACY_OUTCOME_RULE),
                              matching_version=saved.get('matching_version'))
        if derived != saved:
            raise ValueError('Saved report differs from replay')
        return derived
