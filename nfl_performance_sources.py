"""Versioned NFL payout-evaluation adapters; no network or storage side effects."""
from decimal import Decimal
import nfl_schedule as schedule
import nfl_comparison_board as board
import retrieve_kalshi_nfl as kalshi

D = Decimal


def weekly_games(raw, season, week):
    """Resolve the same explicit query as legacy schedule parsing, retaining summaries."""
    return schedule.parse_details(raw, season, week)[1]


def schedule_inputs(raw, season, week):
    """Pure compact extraction shared by receipt and outcome parsing.

    Keep only fields read by outcomes_from_games after complete schedule parsing.
    Missing team IDs stay missing, preserving the original diagnostic.
    """
    rows, games = schedule.parse_details(raw, season, week)
    compact = []
    for g in games:
        value = {k: g[k] for k in ('id', 'status')}
        for side in ('homeTeam', 'awayTeam'):
            value[side] = {k: g[side][k] for k in ('id',) if k in g[side]}
        if 'summary' in g:
            summary = g['summary']
            if isinstance(summary, dict):
                nonempty = bool(summary)
                summary = {k: summary[k] for k in
                    ('gameId', 'phase', 'quarter', 'startTime', 'homeTeam', 'awayTeam') if k in summary}
                for side in ('homeTeam', 'awayTeam'):
                    team = summary.get(side)
                    if isinstance(team, dict):
                        team = {k: team[k] for k in ('teamId', 'score') if k in team}
                        score = team.get('score')
                        if isinstance(score, dict):
                            team['score'] = {k: score[k] for k in
                                ('total', 'q1', 'q2', 'q3', 'q4', 'ot') if k in score}
                        summary[side] = team
                if nonempty and not summary:
                    summary = {'_source_nonempty': True}
            value['summary'] = summary
        compact.append(value)
    return rows, compact


LEGACY_OUTCOME_RULE = 'nfl-weekly-outcome-v1'
OVERTIME_OUTCOME_RULE = 'nfl-weekly-outcome-v2'


def outcomes(raw, season, week, *, outcome_rule=LEGACY_OUTCOME_RULE):
    if outcome_rule not in (LEGACY_OUTCOME_RULE, OVERTIME_OUTCOME_RULE):
        raise ValueError('Unsupported weekly outcome rule')
    return outcomes_from_games(weekly_games(raw, season, week), outcome_rule=outcome_rule)


def outcomes_from_games(games, *, outcome_rule=LEGACY_OUTCOME_RULE):
    if outcome_rule not in (LEGACY_OUTCOME_RULE, OVERTIME_OUTCOME_RULE):
        raise ValueError('Unsupported weekly outcome rule')
    final_phases = ('FINAL', 'FINAL_OVERTIME') if outcome_rule == OVERTIME_OUTCOME_RULE else ('FINAL',)
    result = {}
    for game in games:
        row = dict(state='awaiting-outcome', payout=None, issues=[], start=None)
        result[game['id']] = row
        try:
            summary = game.get('summary')
            if not summary:
                continue
            if summary['gameId'] != game['id']:
                raise ValueError('Summary game identity mismatch')
            for side in ('home', 'away'):
                if summary[side + 'Team']['teamId'] != game[side + 'Team']['id']:
                    raise ValueError('Summary team identity mismatch')
            if summary.get('startTime'):
                kalshi.aware(summary['startTime'])
                row['start'] = summary['startTime']
            phase, quarter = summary.get('phase'), summary.get('quarter')
            if phase not in final_phases or quarter != 'END_OF_GAME':
                if phase in final_phases or quarter == 'END_OF_GAME' or game['status'] in ('FINAL', 'FINAL_OVERTIME', 'COMPLETED'):
                    raise ValueError('Conflicting final markers')
                continue
            if game['status'] not in ('SCHEDULED', 'FINAL', 'FINAL_OVERTIME', 'COMPLETED'):
                raise ValueError('Unsupported outer result status')
            scores = []
            for side in ('home', 'away'):
                score = summary[side + 'Team']['score']
                total = score['total']
                if type(total) is not int or total < 0:
                    raise ValueError('Invalid final score')
                periods = [score[k] for k in ('q1', 'q2', 'q3', 'q4', 'ot') if k in score]
                if any(type(v) is not int or v < 0 for v in periods):
                    raise ValueError('Invalid period score')
                if all(k in score for k in ('q1', 'q2', 'q3', 'q4', 'ot')) and sum(periods) != total:
                    raise ValueError('Final score does not reconcile')
                scores.append(total)
            row.update(state='final', home_score=scores[0], away_score=scores[1],
                       payout='1' if scores[0] > scores[1] else '0' if scores[0] < scores[1] else '0.5')
            if game['status'] == 'SCHEDULED':
                row['issues'].append('Outer SCHEDULED; validated summary '+phase)
        except (ValueError, KeyError, TypeError) as exc:
            row.update(state='unresolved-outcome', payout=None)
            row['issues'].append(str(exc))
    return result


def midpoint(game, summary, markets, *, matching_version=None):
    """Match only the designated home YES market; price/cost never selects a route."""
    if matching_version not in (None, board.MATCHING_VERSION):
        raise ValueError('Unsupported weekly matching version')
    if summary.get('state') not in ('complete', 'partial') or not summary.get('catalog_complete'):
        raise ValueError('Incomplete market catalog/capture')
    if not game['kickoff']:
        raise ValueError('Unknown kickoff')
    day = kalshi.aware(game['kickoff']).astimezone(board.NY).date().isoformat()
    candidates = []
    for market in markets:
        try:
            teams, yes_team, market_day = board.strict_market(market, matching_version)
        except (ValueError, KeyError, TypeError):
            continue
        if teams == {game['home'], game['away']} and yes_team == game['home'] and market_day == day:
            candidates.append(market)
    if len(candidates) != 1:
        raise ValueError('Missing or ambiguous home YES market')
    market = candidates[0]
    if market.get('status') not in ('open', 'active'):
        raise ValueError('Market is not open')
    rows = [r for r in summary['rows'] if r['ticker'] == market['ticker']]
    if len(rows) != 1 or rows[0]['state'] != 'captured':
        raise ValueError('Missing valid two-sided book')
    row = rows[0]
    ask = kalshi.number(row['offers']['yes']['offer_price'], True)
    bid = 1 - kalshi.number(row['offers']['no']['offer_price'], True)
    if bid > ask:
        raise ValueError('Crossed book')
    return dict(ticker=market['ticker'], bid=str(bid), ask=str(ask), value=str((bid + ask) / 2),
                started_at=row['book_started_at'], received_at=row['book_received_at'],
                metadata_received_at=row['metadata_received_at'])


def error_scores(elway, kalshi_value, payout):
    e, k, y = (kalshi.number(str(v), True) for v in (elway, kalshi_value, payout))
    if y not in (D(0), D('.5'), D(1)):
        raise ValueError('Unsupported payout')
    a, b = (e-y)**2, (k-y)**2
    return dict(elway_error=str(a), kalshi_error=str(b), difference=str(b-a))
