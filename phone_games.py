"""Offline-only projection from saved reader evidence. Never imported at the origin."""
from datetime import datetime, timezone, timedelta, time
import json
import os
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo

from phone_schema import MLB, MAX_BYTES, check, code, validate_games

CT = ZoneInfo('America/Chicago')


def moment(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z','+00:00'))
    check(value.utcoffset() is not None)
    return value.astimezone(CT)


def game(kind, away, home, when=None, *, day=None, model=None, market=None,
         final=None, model_loss=None, market_loss=None):
    def number(x):
        check(type(x) is not bool)
        return None if x is None else float(x)
    minute = None
    if when:
        local = moment(when)
        day, minute = local.date().isoformat(), local.hour*60 + local.minute
    return dict(away=away, home=home, day=day, minute=minute, kind=kind,
                model=number(model), market=number(market), final=final,
                model_loss=number(model_loss), market_loss=number(market_loss))


def section(rows, asof=None, limited=False, warning=None):
    rows.sort(key=lambda g: (g['day'] or '', g['minute'] or 0), reverse=True)
    return dict(rows=rows[:1200], warning=warning, total=len(rows), limited=limited or len(rows)>1200,
                asof=int(asof.timestamp()) if asof else None)


def nfl_coverage(r):
    from performance_reader import week2_2026_limitation
    enrolled = r['starting_cohort']['eligible_population'] if r.get('starting_cohort') else r['population']
    gap = week2_2026_limitation(r)
    return bool(gap or r['paired_games'] < enrolled or r.get('selection_issue') or r.get('diagnostics')), gap


class ReportCache:
    """One process-local projection, reusable only for an identical verified store."""
    def __init__(self):
        self.saved = None

    def read(self, root, now):
        from performance_reader import NFLReader
        from copy import deepcopy
        reader = NFLReader(root)
        if self.saved:
            key, result = self.saved
            if key == (root, reader.cache.scan()[0]) and result[1] <= now:
                return deepcopy(result)
            self.saved = None
        try:
            reader._engine = reader.cache.prepare()
            check(reader._engine is not None)
            result = _reports(reader, now)
            reader.cache.verify()
            self.saved = ((root, reader.cache.identity), deepcopy(result))
            return result
        finally:
            reader._engine = None
            reader.cache.clear()


def nfl_reports(root, now, cache=None):
    if cache is not None:
        return cache.read(root, now)
    return ReportCache().read(root, now)


def _reports(reader, now):
    catalog = reader.catalog()
    season = max(r['season'] for r in catalog)
    rows, seen, boundaries = [], set(), []
    limited = week_two = False
    for week in sorted({r['week'] for r in catalog if r['season']==season}):
        r = reader.selected(season, week)
        boundaries.append(moment(r['boundary']))
        check(boundaries[-1] <= now)
        partial, gap = nfl_coverage(r)
        limited |= partial
        week_two |= gap
        dates = reader.game_dates(r)
        check(sum(g['state']=='scored' for g in r['games']) == r['paired_games'])
        for g in r['games']:
            key = g['game_id']
            check(key not in seen)
            seen.add(key)
            o = g['outcome'] or {}
            scores = g['scores'] if g['state']=='scored' else {}
            rows.append(game('Report',g['away'],g['home'],dates.get(key),
                model=(g['elway'] or {}).get('central'), market=(g['kalshi'] or {}).get('value'),
                final=[o['away_score'],o['home_score']] if o.get('state')=='final' else None,
                model_loss=scores.get('elway_error'),market_loss=scores.get('kalshi_error')))
    return rows, max(boundaries), limited, week_two


def sport_board(folder):
    """Verify the selected comparison's sporting inputs, ignoring activity overlays."""
    from nfl_comparison_board import VERSION, derive, read_inputs
    import hashlib
    check(folder.resolve() == folder)
    manifest = json.loads((folder/'complete.json').read_bytes())
    check(manifest['schema']==VERSION)
    raw = (folder/'comparison.json').read_bytes()
    check(hashlib.sha256(raw).hexdigest()==manifest['files']['comparison.json'])
    saved = json.loads(raw)
    saved.pop('activity',None)
    inputs = folder/'inputs'
    check(inputs.resolve()==inputs)
    for path in inputs.rglob('*'):
        check(not path.is_symlink())
        if path.is_dir() or path in (inputs/'activity.csv',inputs/'activity-receipt.json'):
            continue
        key = path.relative_to(folder).as_posix()
        check(hashlib.sha256(path.read_bytes()).hexdigest()==manifest['files'][key])
    result = derive(*read_inputs(inputs),saved['generated_at'],matching_version=saved.get('matching_version'))
    check(saved == result)
    return result


def nfl(root, boards, now, cache=None):
    from nfl_predictions import folders
    rows, times, limited = [], [], False
    week_two = False
    try:
        rows, cutoff, limited, week_two = nfl_reports(root/'performance',now,cache)
        times.append(cutoff)
    except Exception:
        limited = True
    try:
        saved = [sport_board(p) for p in folders(root,boards)]
        latest = max(moment(s['generated_at']) for s in saved)
        check(latest <= now)
        times.append(latest)
        season = max(s['season'] for s in saved)
        upcoming = []
        for s in saved:
            if s['season'] != season:
                continue
            for g in s['games']:
                if not g['kickoff'] or moment(g['kickoff']) <= now:
                    continue
                home, = [o for o in g['outcomes'] if o['team']==g['home']]
                best = home['best']
                upcoming.append(game('Board',g['away'],g['home'],g['kickoff'],
                    model=(home['payout'] or {}).get('central') if not g['issues'] else None,
                    market=best['cost']['price'] if best and best['usable'] else None))
    except Exception:
        limited = True
    else:
        rows.extend(upcoming)
    return section(rows,max(times,default=None),limited, "week2" if week_two else None)


def mlb_coverage(report, projection):
    gap = bool(report.coverages[0].unknown_calendar_dates)
    return gap or len(projection['scored_ids']) < len(projection['eligible_ids']), gap


def baseball(root, now):
    from performance_reader import MLBReader, safe_path
    from mlb_performance_view import _retained, _json, validate
    def team(key):
        check(key.startswith('mlb-team:'))
        return MLB[int(key.split(':')[1])]
    rows, times, limited = [], [], False
    calendar_gap = False
    for phase, path in [('Regular',root), ('Postseason',root/'postseason')]:
        if not path.is_dir():
            continue
        try:
            check(path.resolve()==path)
            assets,state = MLBReader(path).assets()
            ref = state['live']
            report, projections, envelope, _, _ = _retained(path,'live',ref)
            check(not envelope['synthetic_validation'] and report.context.report_generated_at <= now)
            key = ref['package_id']
            analysis = _json(assets['packages/'+key+'/analysis.json'])
            payload = _json(safe_path(path,'matches/'+key+'.json').read_bytes())
            matches = validate(payload,key,analysis,projections['scopes'][0])
            batch = [game(phase,team(r['away']),team(r['home']),r['start'],
                     market=r['probability'],market_loss=r['score'],
                     final=[r['away_score'],r['home_score']] if r['score'] is not None else None)
                     for r in matches]
            partial, gap = mlb_coverage(report,projections['scopes'][0])
            limited |= partial
            calendar_gap |= gap
            rows.extend(batch)
            times.append(report.context.report_generated_at)
            limited |= bool((state.get('last_attempt') or {}).get('status') in ('failed','running'))
        except Exception:
            limited = True
    return section(rows,max(times,default=None),limited or not times, "calendar" if calendar_gap else None)


def college(root, now):
    import ncaa_scores
    import ncaa_view
    from ncaa_aliases import load_registry
    pilot = root/'NCAA-pilot-202612'
    today = now.astimezone(CT).date()
    registry_path = pilot/'collector/ncaa_teams_2026_27.csv'
    check(registry_path.resolve() == registry_path)
    registry = load_registry(registry_path.read_bytes())
    codes = {r['location']:r['espn_code'] for r in registry.values()}
    valid = set(codes.values())
    rows, limited = [], False
    def label(value):
        return value if code(value) and value in valid else 'UNK'
    for offset in range(7):
        day = (today+timedelta(days=offset)).isoformat()
        view = ncaa_view.preview(pilot,day,now) if offset else ncaa_view.snapshot(root,day,now)
        limited |= bool(view['alerts'] or (not view['rows'] and view.get('headline')!='No games scheduled'))
        for g in view['rows']:
            kind = 'Advance' if offset else {'pre':'Pregame','earlier':'Earlier'}.get(g['status'],'Unverified')
            when = datetime.fromtimestamp(g['order'],CT) if offset else None
            if not offset and g['tip']:
                when = datetime.combine(today,time.fromisoformat(g['tip']),CT)
                if when.hour == 23:  # ESPN schedule date is Eastern.
                    when -= timedelta(days=1)
            p = None
            if offset:
                a = g.get('advance')
                if a and a['precision'] != 'bounds':
                    p = float(a['values'][1].removesuffix('%'))/100
            elif not (g.get('bounded') or g.get('withheld')):
                p = g['p'][1]/100
            price = (g['bid']+g['ask'])/200 if 'bid' in g and kind in ('Pregame','Advance') else None
            rows.append(game(kind,label(g['t'][0]),label(g['t'][1]),when,day=day,model=p,market=price))
    try:
        history = ncaa_scores.history(root,today.isoformat(),now)
        limited |= bool(history['notes'])
        for g in history['games']:
            c,k = g.get('c'),g.get('k')
            rows.append(game('History',label(codes.get(g['a'])),label(codes.get(g['b'])),
                day=g['day'],final=g.get('score'),model=c['p']/100 if c else None,
                market=k['p']/100 if k else None,model_loss=c and c['loss'],market_loss=k and k['loss']))
    except Exception:
        limited = True
        rows = [g for g in rows if g['kind']!='History']
    return section(rows,limited=limited or any('UNK' in (g['home'],g['away']) for g in rows))


def build(nfl_data, comparisons, mlb, ncaa, now, cache=None):
    data = dict(version='games-1',built=int(now.timestamp()),NFL=None,MLB=None,NCAA=None)
    for sport, fn, args in [('NFL',nfl,(nfl_data,comparisons)),('MLB',baseball,(mlb,)),('NCAA',college,(ncaa,))]:
        try:
            check(all(p.resolve()==p and p.is_dir() for p in args))
            data[sport] = fn(*args,now,cache) if sport=="NFL" else fn(*args,now)
            validate_games(data,now.timestamp())
        except Exception:
            data[sport] = None
    return data


def publish(data, directory):
    check(directory.resolve()==directory and not directory.stat().st_mode & 0o077)
    raw = json.dumps(validate_games(data,datetime.now(timezone.utc).timestamp()),
                     allow_nan=False,separators=(',',':')).encode()
    check(len(raw)<=MAX_BYTES)
    f = tempfile.NamedTemporaryFile(dir=directory,delete=False)
    try:
        with f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name,directory/'games.json')
    finally:
        Path(f.name).unlink(missing_ok=True)


def refresh(paths, directory, cache, *, clock=lambda: datetime.now(timezone.utc)):
    """Stamp at scan start. A slow build must never look newer than its inputs."""
    start = clock()
    data = build(*paths,start,cache)
    end = clock()
    check(0 <= (end-start).total_seconds() < 300)
    check(start.astimezone(CT).date()==end.astimezone(CT).date())
    publish(data,directory)


def worker(paths, directory, scratch, *, repeat=False):
    import fcntl
    import time
    import shutil
    roots = (*paths, directory, scratch)
    check(all(p.resolve()==p and p.is_dir() for p in roots))
    check(len(set(roots))==len(roots) and all(not a.is_relative_to(b) for a in roots for b in roots if a!=b))
    for private in (directory,scratch):
        check(private.stat().st_uid==os.getuid() and not private.stat().st_mode & 0o077)
    tempfile.tempdir = str(scratch)
    cache = ReportCache()
    with (scratch/'worker.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        # The dedicated scratch tree holds no source or state. Recover only
        # abandoned replay directories after acquiring the exclusive lease.
        for orphan in scratch.glob('pops-nfl-reader-*'):
            check(orphan.is_dir() and not orphan.is_symlink() and orphan.stat().st_uid==os.getuid())
            shutil.rmtree(orphan)
        while True:
            check(shutil.disk_usage(scratch).free >= 4*1024**3)
            refresh(paths,directory,cache)
            if not repeat:
                return
            time.sleep(120)


if __name__ == '__main__':
    import sys
    os.umask(0o077)
    args = sys.argv[1:]
    repeat = args[:1]==['--repeat']
    nfl_data, comparisons, mlb, ncaa, drop, scratch = map(Path,args[int(repeat):])
    worker((nfl_data,comparisons,mlb,ncaa),drop,scratch,repeat=repeat)
