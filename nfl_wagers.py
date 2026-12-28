"""Read-only decision review of closed positions and time-qualified ELWAY estimates."""
from collections import defaultdict
from decimal import Decimal as D
from functools import lru_cache
from html import escape
import json
import re

import nfl_accounting as accounting
from nfl_accounting import purchases, summarize
import nfl_comparison_board as board
import nfl_completion as completion
import nfl_forecast_import as source
from nfl_board_view import dollars
from performance_reader import page, date, instant

BANDS = ('At least 5¢', '0 to under 5¢', 'Below 0¢')


@lru_cache(maxsize=256)
def verified(record_bytes, raw, receipt_bytes):
    record = json.loads(record_bytes)
    board.validated_forecast(record, raw, json.loads(receipt_bytes))
    return record


def forecast_history(root, season, weeks):
    history = defaultdict(list)
    for path in sorted((root/'forecasts/verified').glob('*.json')):
        encoded = path.read_bytes()
        record = json.loads(encoded)
        review = record['review']
        if review['season'] != season or review['week'] not in weeks:
            continue
        key = review['source_sha256']
        if not re.fullmatch('[a-f0-9]{64}', key):
            raise ValueError('Invalid forecast source identifier')
        folder = root/'forecasts/sources'/key
        raw = folder/('source.xlsx' if record['schema'].startswith('elway-excel') else 'image')
        record = verified(encoded, raw.read_bytes(), (folder/'receipt.json').read_bytes())
        available = max(instant(record['verified_at']), instant(record['source']['imported_at']))
        updated = instant(review['updated_at'])
        if updated > available or path.stem != record['verification_id']:
            raise ValueError('Invalid forecast identity or chronology')
        for row in record['rows']:
            pair = review['week'], row['home'], row['away']
            history[pair].append((updated, available, row, bool(review.get('file_time'))))
    return history


def decision_value(lot, game, history):
    opened = instant(lot['opened'])
    if not game.get('kickoff') or opened >= instant(game['kickoff']):
        return None, 'No pregame comparison'
    choices = [item for item in history if item[1] < opened]
    if not choices:
        return None, 'No verified forecast before fill'
    newest = max(item[0] for item in choices)
    candidates = [item for item in choices if item[0] == newest]
    if any(proxy for _, _, _, proxy in candidates):
        return None, 'Publication time unconfirmed'
    versions = {(r['home_win'], r['away_win'], r['neutral']) for _, _, r, _ in candidates}
    if len(versions) != 1:
        return None, 'Conflicting forecasts'
    home, away, neutral = versions.pop()
    if game['neutral'] != neutral:
        return None, 'Venue designation differs'
    prices = (home, away) if lot['team'] == game['home'] else (away, home)
    return D(board.payout_range(*prices)['central']), date(newest.isoformat())


def pct(n):
    return '—' if n is None else f'{n*100:.1f}%'


def table(headers, rows):
    return ('<div class="table-wrap"><table><thead><tr>'+
            ''.join('<th>'+h+'</th>' for h in headers)+'</tr></thead><tbody>'+
            ''.join('<tr>'+''.join('<td>'+c+'</td>' for c in cells)+'</tr>' for cells in rows)+
            '</tbody></table></div>')


GROUPS = {
    'verified': 'Pregame · verified ELWAY',
    'unverified': 'Pregame · unverified ELWAY',
    'live': 'At or after kickoff',
    'unknown': 'Kickoff unknown',
}


def classify(lot, game, history):
    if not game.get('kickoff'):
        return 'unknown', None, 'Kickoff time unavailable'
    if instant(lot['opened']) >= instant(game['kickoff']):
        return 'live', None, 'At or after scheduled kickoff'
    if history is None:
        return 'unverified', None, 'Forecast history could not be verified'
    value, note = decision_value(lot, game, history)
    if note == 'Publication time unconfirmed':
        note = 'Workbook verified before purchase, publication time unconfirmed'
    return ('verified' if value is not None else 'unverified'), value, note


def entry_band(edge, quantity=1):
    if edge >= D('.05') * quantity:
        return BANDS[0]
    return BANDS[1] if edge >= 0 else BANDS[2]


def purchase_bands(rows):
    by_purchase = defaultdict(list)
    for row in rows:
        by_purchase[accounting.purchase_key(row)].append(row)

    bands = defaultdict(list)
    for lots in by_purchase.values():
        values = {lot['value'] for lot in lots}
        if None in values or len(values) != 1:
            continue
        quantity = sum(D(lot['quantity']) for lot in lots)
        risk = sum(lot['risk'] for lot in lots)
        # Compare in dollars to avoid rounding the weighted per-contract price.
        expected = values.pop() * quantity - risk
        bands[entry_band(expected, quantity)].extend(lots)
    return bands


def breakdown(rows, season, order):
    cells = []
    for key, label in list(GROUPS.items()) + [('all', 'All closed singles')]:
        group = [r for r in rows if key == 'all' or r['group'] == key]
        if key == 'unknown' and not group:
            continue
        count, equal = purchases(group)
        stake, net, roi = summarize(group)
        href = f'?season={season}&amp;sort={order}&amp;group={key}#ledger'
        cells.append([f'<a href="{href}">{label}</a>', str(len({r['game_id'] for r in group})),
                      str(count), dollars(stake), dollars(net, True), pct(roi), pct(equal)])
    return ('<section class="panel"><h2>Closed singles by purchase timing</h2>'
            '<p>Select a group to see its ledger. A game can appear in more than one group. '
            'Each purchase counts once. Equal stakes gives each purchase the same weight.</p>'
            + table(['Group', 'Games', 'Purchases', 'Committed', 'Net profit', 'Return', 'Equal stakes'], cells)
            + '<p>Verified means a forecast with a confirmed publication time was recorded before purchase. '
            'The comparison below shows which verified entries cleared the 5¢ threshold. '
            'Live entries use scheduled kickoff.</p></section>')


def ledger(rows, order):
    keys = {'date':lambda r:instant(r['opened']), 'stake':lambda r:r['risk'],
            'profit':lambda r:r['profit'], 'edge':lambda r:(r['edge'] is not None,r['edge'] or 0)}
    cells = []
    for r in sorted(rows, key=keys[order], reverse=True):
        q = D(r['quantity'])
        cells.append([escape(r['match'])+'<small>'+escape(date(r['opened']))+'</small>',
                      escape(r['side'].upper()+' '+r['yes_team']),str(q),dollars(r['risk']),
                      f"{100*r['risk']/q:.2f}¢",
                      ('—' if r['value'] is None else f"{100*r['value']:.2f}¢")+
                      '<small>'+escape(r['forecast'])+'</small>',
                      '—' if r['edge'] is None else f"{100*r['edge']:+.2f}¢",
                      '—' if r['edge'] is None else dollars(q*r['edge'],True),
                      dollars(r['profit'],True), 'Early sale' if r['kind']=='sale' else 'Settlement'])
    return table(['Game / purchase','Contract','Quantity','Committed','All-in entry','ELWAY at entry',
                  'Difference','Expected profit if held','Actual net','Exit'], cells)


def render(root, query, *, latest=None, additional_schedule_root=None):
    try:
        now = source.now()
        default_season = instant(now).year - (instant(now).month <= 2)
        season = int(query.get('season',[default_season])[0])
        order = query.get('sort',['date'])[0]
        if order not in ('date','stake','profit','edge') or not 2000 <= season <= 2100:
            raise ValueError('Invalid season or sort')
        selected = query.get('group', ['all'])[0]
        if selected != 'all' and selected not in GROUPS:
            raise ValueError('Invalid ledger group')
        observations, diagnostics = completion.latest(root, season, now, additional_root=additional_schedule_root)
        from nfl_activity import transaction_games
        schedule = transaction_games(observations)
        games = {g['game_id']:g for g in schedule}
        coverage = {}
        lots, issues = accounting.load(root, schedule, now, coverage=coverage)
        review = accounting.review_items(issues, coverage, schedule, now)
        warnings = []
        freshness = None
        if latest is not None:
            pair = [latest.get(k, {}) for k in ('activity', 'pnl')]
            if any(item.get('state') != 'ready' for item in pair):
                freshness = 'Cannot verify the latest Kalshi files. Check the downloads folder.'
            elif tuple(item['fingerprint'] for item in pair) not in coverage.get('pairs', set()):
                freshness = ('The latest Kalshi file pair has not been imported. '
                             '<a href="/#accounting">Open Bet Sheet and select Update accounting</a>.')
        if review:
            warnings.append('Review excluded records below. ' + ' · '.join(
                escape(i.get('ticker', 'Accounting history')) for i in review))
        if diagnostics or any(x.get('error') for x in observations.values()):
            warnings.append('Schedule coverage could not be verified.')
        try:
            history = forecast_history(root,season,{games[r['game_id']]['week'] for r in lots})
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
            history = None
        rows = []
        for lot in lots:
            g = games[lot['game_id']]
            group, value, note = classify(lot, g, None if history is None else
                                          history[g['week'], g['home'], g['away']])
            risk = D(lot['cost'])+D(lot['opening_fee'])
            edge = value-risk/D(lot['quantity']) if value is not None else None
            rows.append(dict(lot, group=group, risk=risk,profit=D(lot['profit']),value=value,edge=edge,forecast=note,
                             match=g['away']+' at '+g['home']))
        risk, profit, roi = summarize(rows)
        fees = sum(D(r['opening_fee'])+D(r['closing_fee']) for r in rows)
        body = f'<section class="panel"><h2>My Wagers · {season} NFL singles</h2>'
        body += '<p>Only closed NFL game-winner singles count toward these totals. Combos and other account activity are excluded.</p>'
        if freshness:
            body += '<p class="notice">Export freshness · ' + freshness + '</p>'
        if warnings:
            body += ('<div role="alert" style="background:#fff4df;color:#713700;border-left:5px solid #ac5300;padding:14px;overflow-wrap:anywhere">'
                     '<strong>Incomplete accounting</strong> · Profit and return may change. '
                     + ' '.join(warnings) + '</div>')
        game_count = len({r['game_id'] for r in rows})
        body += (f'<p>Reconciled closed singles · {len(rows)} closed lot{"s" if len(rows)!=1 else ""} '
                 f'across {game_count} game{"s" if game_count!=1 else ""}</p><div class="metrics">')
        for name,value in [('Realized net profit',dollars(profit,True)),('Committed, including entry fees',dollars(risk)),
                           ('Return on committed dollars',pct(roi)),('Fees paid',dollars(fees))]:
            body += f'<div class="metric">{name}<b>{value if rows else "—"}</b></div>'
        body += '</div>'
        count, equal = purchases(rows)
        if equal is not None:
            body += (f'<p>Equal dollars per purchase would have returned <b>{pct(equal)}</b> '
                     f'across the same {count} purchase{"s" if count!=1 else ""}, compared with '
                     f'your <b>{pct(roi)}</b>. Split fills and closes share one purchase.</p>')
        if len(issues) > len(review):
            body += f'<p>{len(issues)-len(review)} future markets have recorded trades. They are excluded from realized returns.</p>'
        if review or diagnostics or any(x.get('error') for x in observations.values()):
            body+='<details><summary>Accounting and schedule coverage · '+str(len(review))+' accounting notices</summary>'
            for issue in review+diagnostics+[x for x in observations.values() if x.get('error')]:
                body+='<p>'+escape(issue.get('ticker','')+' '+str(issue.get('reason') or issue.get('error') or issue.get('completion','')))+'</p>'
            body+='</details>'
        body += '</section>' + breakdown(rows, season, order)
        body+='<section class="panel"><h2>Verified pregame purchases · Price paid versus ELWAY</h2><p>Each purchase uses one weighted average entry price including fees. The ledger shows individual lots. Expected profit assumes holding through settlement.</p>'
        bands = purchase_bands(rows)
        cells=[]
        for band in BANDS:
            group=bands[band]
            stake,net,ret=summarize(group)
            expected = sum(D(r['quantity']) * r['value'] - r['risk'] for r in group)
            cells.append([band,str(len({r['game_id'] for r in group})),dollars(stake),
                          dollars(expected,True) if group else '—',dollars(net,True),pct(ret)])
        body+=table(['ELWAY minus entry','Games','Committed','Expected if held','Actual net','Return'],cells)+'</section>'
        visible = [r for r in rows if selected == 'all' or r['group'] == selected]
        body += '<section class="panel" id="ledger"><h2>Wager ledger</h2><form action="#ledger">'
        body += '<label>Show <select name="group">'
        for key,label in [('all','All closed singles'), *GROUPS.items()]:
            if key != 'unknown' or selected == key or any(r['group']==key for r in rows):
                body += f'<option value="{key}"' + (' selected' if selected == key else '') + f'>{label}</option>'
        body += '</select></label> <input type="hidden" name="season" value="'+str(season)+'"><label>Sort by <select name="sort">'
        for key,label in [('date','Latest purchase'),('stake','Largest stake'),('profit','Largest profit'),('edge','Largest model advantage')]:
            body+=f'<option value="{key}"'+(' selected' if order==key else '')+'>'+label+'</option>'
        body+='</select></label> <button>Apply</button></form>'+(ledger(visible,order) if visible else '<p>No closed singles in this group.</p>')+'</section>'
        return page('nfl',body,'wagers')
    except (OSError,ValueError,KeyError,ArithmeticError,TypeError) as exc:
        return page('nfl','<section class="panel"><h2>My Wagers unavailable</h2><p>'+escape(str(exc))+'</p></section>','wagers')
