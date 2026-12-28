"""Read-only official completion display v1; independent of research replay."""
import json
from datetime import timezone
from pathlib import Path
import nfl_schedule as schedule
from nfl_performance_sources import weekly_games

VERSION = 'nfl-completion-display-v1'
FINAL_PHASES = ('FINAL', 'FINAL_OVERTIME')


def summaries(raw, season, week):
    """Validate sporting finality, never infer it from an account settlement."""
    rows = {}
    for game in weekly_games(raw, season, week):
        result = dict(state='awaiting', issues=[], phase=None)
        rows[game['id']] = result
        try:
            summary = game.get('summary')
            if not summary:
                if game['status'] != 'SCHEDULED':
                    raise ValueError('Schedule status without a supported summary')
                continue
            if summary['gameId'] != game['id']:
                raise ValueError('Summary game identity mismatch')
            for side in ('home', 'away'):
                if summary[side+'Team']['teamId'] != game[side+'Team']['id']:
                    raise ValueError('Summary team identity mismatch')
            phase, quarter = summary.get('phase'), summary.get('quarter')
            result['phase'] = phase
            if phase not in FINAL_PHASES or quarter != 'END_OF_GAME':
                if phase in FINAL_PHASES or quarter == 'END_OF_GAME' or game['status'] in (*FINAL_PHASES, 'COMPLETED'):
                    raise ValueError('Conflicting final markers')
                if phase not in (None, 'PREGAME', 'IN_PROGRESS'):
                    raise ValueError('Unsupported game phase')
                continue
            if game['status'] not in ('SCHEDULED', *FINAL_PHASES, 'COMPLETED'):
                raise ValueError('Unsupported outer result status')
            scores = {}
            for side in ('home', 'away'):
                score = summary[side+'Team']['score']
                total = score['total']
                if type(total) is not int or total < 0:
                    raise ValueError('Invalid final score')
                periods = [score[k] for k in ('q1', 'q2', 'q3', 'q4', 'ot') if k in score]
                if any(type(v) is not int or v < 0 for v in periods):
                    raise ValueError('Invalid period score')
                if sum(periods) > total or (all(k in score for k in ('q1', 'q2', 'q3', 'q4', 'ot')) and sum(periods) != total):
                    raise ValueError('Final score does not reconcile')
                scores[side+'_score'] = total
            result.update(state='final', overtime=phase == 'FINAL_OVERTIME', **scores)
            if game['status'] == 'SCHEDULED':
                result['issues'].append('Outer SCHEDULED; validated summary '+phase)
        except (ValueError, KeyError, TypeError) as exc:
            result.update(state='unresolved', issues=[str(exc)])
    return rows


def _agreed_identities(receipts):
    """Only matching schedule facts may survive a disputed sporting result."""
    def keys(receipt):
        for game in receipt['games']:
            if game['kickoff']:
                yield (game['game_id'], game['season'], game['week'], game['home'],
                       game['away'], game['neutral'],
                       schedule.aware(game['kickoff']).astimezone(timezone.utc))

    common = set.intersection(*(set(keys(r)) for r in receipts))
    return [dict(game_id=gid, season=season, week=week, home=home, away=away,
                 neutral=neutral, kickoff=kickoff.isoformat())
            for gid, season, week, home, away, neutral, kickoff in sorted(common)]


def latest(root, season, now, *, additional_root=None):
    """Select newest observed weekly receipt, including failures; never backfill."""
    candidates = {}
    diagnostics = []
    unplaced = {}
    # Compare all roots before resolving ties. The receipt is a weekly unit.
    roots = {Path(root)}
    if additional_root is not None:
        roots.add(Path(additional_root))
    for path in sorted(p for base in roots for p in base.glob('schedules/*/receipt.json')):
        try:
            metadata = path.read_bytes()
            receipt = json.loads(metadata)
            if receipt['season'] != season:
                continue
            try:
                at = schedule.aware(receipt['completed_at'])
            except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
                if additional_root is None:
                    raise
                week = receipt['week']
                schedule.scope(season, week)
                unplaced.setdefault(week, []).append(dict(
                    source=str(path.parent), observed_at=receipt.get('completed_at')))
                continue
            if at > schedule.aware(now):
                continue
            week = receipt['week']
            schedule.scope(season, week)
            candidates.setdefault(week, []).append((at, path, receipt['completed_at'], schedule.digest(metadata)))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, IndexError) as exc:
            diagnostics.append(dict(completion='Unreadable official receipt: '+str(path)+': '+str(exc)))
    selected = {}
    for week, options in candidates.items():
        newest = max(item[0] for item in options)
        tied = [(p, stamp, digest) for at, p, stamp, digest in options if at == newest]
        origins = [dict(source=str(p.parent), observed_at=stamp) for p, stamp, _ in tied]
        decoded = []
        failures = []
        for path, stamp, fingerprint in tied:
            try:
                raw = (path.parent/'source.html').read_bytes()
                metadata = path.read_bytes()
                if schedule.digest(metadata) != fingerprint:
                    raise ValueError('Schedule changed during selection')
                receipt = schedule.replay_bytes(
                    metadata, raw,
                    read_started=lambda: (path.parent/'started.json').read_bytes())
                if (receipt['season'], receipt['week'], receipt['completed_at']) != (
                        season, week, stamp):
                    raise ValueError('Schedule changed during selection')
                decoded.append(dict(games=receipt['rows'], outcomes=summaries(raw, season, week),
                                    observed_at=receipt['completed_at'], url=receipt['url'], source=str(path.parent),
                                    raw_sha256=receipt['raw_sha256'], schema=VERSION))
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, IndexError) as exc:
                # Continue so every verified peer can veto a competing match.
                failures.append(str(exc))
        if failures:
            reason = ' | '.join(sorted(set(failures)))
        elif any((x['games'], x['outcomes']) != (decoded[0]['games'], decoded[0]['outcomes'])
                 for x in decoded[1:]):
            reason = 'Conflicting official observations at the same time'
        elif additional_root is not None and len({x['raw_sha256'] for x in decoded}) > 1:
            reason = 'Different schedule payloads with equivalent results require review'
        else:
            reason = None
        if reason is None:
            selected[week] = decoded[0]
        else:
            selected[week] = dict(error=reason, observed_at=newest.isoformat(), source=origins[0]['source'])
        if additional_root is not None:
            selected[week]['origins'] = origins
            if 'error' in selected[week]:
                selected[week].pop('source', None)
                # A verified claim can veto a conflicting match elsewhere, but
                # cannot on its own supply a positive transaction identity.
                selected[week]['contested_claims'] = [
                    game for receipt in decoded for game in receipt['games']]
                # Never recover identity from a partial replay or an older receipt.
                if len(decoded) == len(tied) and len(decoded) > 1:
                    selected[week]['transaction_identities'] = _agreed_identities(decoded)
                diagnostics.append(dict(week=week, reason=selected[week]['error']))
    for week, origins in unplaced.items():
        reason = 'Invalid observation time prevents schedule selection'
        # The unknown clock prevents selection, but cannot erase a verified
        # competing claim. Carry only provenance and exclusions forward.
        prior = selected.get(week, {})
        selected[week] = dict(
            error=reason,
            origins=prior.get('origins', []) + origins,
            contested_claims=prior.get('contested_claims', prior.get('games', [])))
        diagnostics.append(dict(week=week, reason=reason))
    if any('completion' in item for item in diagnostics):
        # An unreadable receipt cannot safely be placed before another observation.
        for week in candidates:
            selected[week] = dict(error='Official receipt could not be verified; see calculation notes')
    return selected, diagnostics


def apply(games, observations, now):
    for game in games:
        game['completed'] = False
        observation = observations.get(game['week'])
        if not observation:
            continue
        info = {k: v for k, v in observation.items() if k not in (
            'games', 'outcomes', 'contested_claims', 'transaction_identities')}
        game['official_result'] = info
        if observation.get('error'):
            info.update(state='unresolved', issues=[observation['error']])
        else:
            matches = [r for r in observation['games'] if (r['home'], r['away']) == (game['home'], game['away'])]
            official = matches[0] if len(matches) == 1 else None
            preview = game['game_id'].startswith('forecast-')
            if official is None or official['neutral'] != game['neutral'] or (not preview and official['game_id'] != game['game_id']):
                info.update(state='unresolved', issues=['Official game identity mismatch or game absent from latest schedule'])
            else:
                if preview:
                    game.update(official)
                info.update(observation['outcomes'][official['game_id']])
                info['outer_status'] = official['status']
        if info['state'] == 'final':
            game['completed'] = True
            game['display_status'] = 'Final'
        elif info['state'] == 'unresolved':
            game['display_status'] = 'Result needs review'
        elif info.get('phase') == 'IN_PROGRESS' or (game['kickoff'] and schedule.aware(game['kickoff']) <= schedule.aware(now)):
            game['display_status'] = 'Started'
        else:
            game['display_status'] = 'Scheduled' if game['kickoff'] else 'Date/time TBD'
        if game['completed'] or info['state'] == 'unresolved' or game['display_status'] == 'Started':
            for outcome in game['outcomes']:
                for route in outcome['routes']:
                    route['usable'] = False
