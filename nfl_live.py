"""Read-only season sheet overlay. Nothing here is an input to saved reports."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import json
from pathlib import Path
import re
import secrets
from zoneinfo import ZoneInfo
import threading

import nfl_comparison_board as board
import nfl_schedule
import retrieve_kalshi_nfl as k
from nfl_periodic_view import stale_after
from performance_reader import safe_path
from nfl_board_view import dollars, display_time, sheet_rows

JS = Path(__file__).with_suffix('.js').read_text()
LOCK = threading.Lock()
BAD = (OSError, ValueError, KeyError, TypeError, IndexError, ArithmeticError, AttributeError)
POINT = ('game_id', 'season', 'week', 'home', 'away', 'kickoff', 'neutral')


def check(ok):
    if not ok:
        raise ValueError("Unverified scheduled quote")


def bind(html, view, pages):
    # Store only this page's replayed weekly inputs, never the user's wagers.
    token = secrets.token_hex(16)
    # Reuse the stock comparator, including the current sort direction.
    start = html.index("const sorted=[...groups]")
    end = html.index("document.querySelectorAll('th').forEach", start)
    sorter = html[start:end]
    html = html[:start] + "sortRows();" + html[end:]
    html = html.replace("let col=6,desc=true;", "let col=6,desc=true;function sortRows(){"+sorter+"}")
    # Only the Mini's live overlay provides a current-quotes checkbox.
    html = html.replace("g.hidden=(week!==", "g.hidden=(document.getElementById('freshOnly')?.checked&&g.dataset.gap==='')||(week!==", 1)
    manual = {}
    for row in sheet_rows(view):
        route = row['route'] or (row['outcome'].get('historical') or {}).get('route')
        if route:
            manual[row['game']['game_id']+'-'+row['outcome']['team']] = route['book_received_at']
    settled = {r['game_id'] for name in ('settlements','settlement_events')
               for r in (view.get('activity') or {}).get(name, [])}
    rows = []
    for game in view['games']:
        if game['game_id'] in settled or game['completed'] or not game['kickoff'] or not game.get('sheet_forecast'):
            continue
        if k.aware(game['kickoff']) <= k.aware(view['generated_at']):
            continue
        row = {key: game[key] for key in (*POINT, 'sheet_forecast')}
        row['outcomes'] = [dict(team=o['team'], payout=o['payout']) for o in game['outcomes']]
        rows.append(row)
    script = JS.replace('MANUAL_TIMES', json.dumps(manual).replace('<', r'\u003c'))
    with LOCK:
        if len(pages) >= 64:
            del pages[next(iter(pages))]
        pages[token] = rows
    note = ('<p class="comparison-note" id="quoteStatus" role="status">Checking scheduled quotes…</p>'
            '<p class="comparison-note">Checks local prices every minute. Recent, stale and archived differences '
            'remain filterable. Current for up to 5 minutes. Recent until the collection interval plus 5 minutes has passed. Stale means overdue. '
            'Times are Central. <label><input type="checkbox" id="freshOnly"> Current quotes only</label></p>')
    expires = k.aware(view['forecast_updated_at']) + timedelta(seconds=board.GUARDS['forecast_seconds'])
    if k.aware(view['generated_at']) >= expires:
        note += ('<p class="comparison-note" role="note"><b>Current comparisons unavailable:</b> '
                 'the selected ELWAY forecast passed its eight-day validity limit on '
                 + display_time(expires.isoformat()) + '. Saved comparisons remain available below. '
                 'A newer verified forecast is required; filtering does not update inputs.</p>')
    html = re.sub(r'<p class="comparison-note">Difference filters.*?</p>', lambda _: note, html, count=1)
    return html.replace('</body>', '<script>'+script.replace('PAGE_TOKEN',token)+'</script></body>')


def load_run(root, name):
    check(re.fullmatch(r'\d{8}T\d{6}-[a-f0-9]{32}', name))
    folder = safe_path(root, 'runs/'+name)
    check(not folder.is_symlink())
    receipt = json.loads(safe_path(folder, 'receipt.json').read_bytes())
    calls = receipt['calls']

    def read(i):
        call = calls[i]
        raw = safe_path(folder, f'call-{i:03d}.body').read_bytes()
        check(k.digest(raw) == call['sha256'] and call['status'] == 200)
        check(k.aware(receipt['start']) <= k.aware(call['started']) <= k.aware(call['end']))
        return raw

    records = []
    for i, call in enumerate(calls):
        if call['kind'] == 'discovery' and call['status'] == 200:
            route, params = call['request']
            records.append(dict(sequence=i, purpose='series' if not records else 'catalog',
                                route=route, params=params, status=200, raw=read(i)))
    series, markets = k.catalog(records)
    check(series.get('fee_type') in ('quadratic', 'quadratic_with_maker_fees')
          and str(series.get('fee_multiplier')) in ('1', '1.0'))
    index = {}
    for market, i in markets:
        try:
            key = board.strict_market(market, board.MATCHING_VERSION)
        except BAD:
            continue
        index.setdefault(key, []).append((market, calls[i]))
    return receipt, index, read


def offers(game, row, run, now):
    receipt, markets, read = run
    check(receipt['prices'][game['game_id']] == row)
    check(all(row['game'][key] == game[key] for key in POINT))
    teams = frozenset((game['home'], game['away']))
    check(row['quotes'].keys() == teams and not row['errors'])
    kick = k.aware(game['kickoff'])
    day = kick.astimezone(board.NY).date().isoformat()
    events, result = set(), []
    for team, quote in row['quotes'].items():
        (market, catalog), = markets[teams, team, day]
        ticker = market['ticker']
        events.add(market['event_ticker'])
        check(ticker == quote['ticker'] and market['status'] in ('open','active'))
        i = quote['call']
        check(type(i) is int and 0 <= i < len(receipt['calls']))
        call = receipt['calls'][i]
        check(call['kind'] == 'prices' and call['request'] == ['/markets/'+ticker+'/orderbook', {'depth':100}])
        check(call['end'] == quote['received'] and call['started'] == quote['started'])
        check(k.aware(catalog['end']) <= k.aware(call['started']) <= k.aware(call['end']) <= now < kick)
        book = k.book_view(json.loads(read(i)), ticker)
        check(Decimal(quote['ask']) == Decimal(book['yes']['offer_price'])
              and Decimal(quote['bid']) == 1 - Decimal(book['no']['offer_price']))
        expires = min(kick, min(k.aware(catalog['end']), k.aware(call['started']))
                      + timedelta(seconds=board.GUARDS['quote_seconds']))
        for side in ('yes','no'):
            price = book[side]['offer_price']
            if Decimal(book[side]['offer_quantity']) >= 1:
                result.append(dict(cost=board.one_contract_cost(price), side=side, yes_team=team,
                                   ticker=ticker, received=quote['received'], expires=expires.timestamp()))
    check(len(events) == 1)
    return result


def display(outcome, routes, now, until):
    team = outcome['team']
    available = [r for r in routes if (r['yes_team'] == team) == (r['side'] == 'yes')]
    if not available:
        return None
    route = min(available, key=lambda r: (r['expires'] <= now.timestamp(),
                                        Decimal(r['cost']['price']), Decimal(r['cost']['total']), r['ticker'], r['side']))
    cost = route['cost']
    value = Decimal(outcome['payout']['central'])
    gap = value - Decimal(cost['total'])
    return dict(contract=route['side'].upper()+' '+route['yes_team'], ticker=route['ticker'],
                price=cost['price'], priceText=dollars(cost['price']), value=str(value),
                valueText=dollars(value), gap=str(gap), gapText=dollars(gap,True),
                before=dollars(value-Decimal(cost['price']),True), fee=dollars(cost['estimated_fee']),
                stamp=k.aware(route['received']).astimezone(ZoneInfo('America/Chicago')).strftime('%m/%d %I:%M:%S %p %Z'), received=route['received'],
                expires=min(until.timestamp(), route['expires']))


def feed(data, token, pages, now=None):
    with LOCK:
        games = pages.get(token)
    if games is None:
        return {'expired':True}
    now = now or datetime.now(timezone.utc)
    root = safe_path(data, 'periodic-v1')
    state = json.loads(safe_path(root, 'state.json').read_bytes())
    check(timedelta() <= now-k.aware(state['last']) <= timedelta(seconds=660))
    schedules, runs, items = {}, {}, {}
    for g in games:
        gid, week = g['game_id'], str(g['week'])
        item = items[gid] = dict(status='Unavailable', kickoff=k.aware(g['kickoff']).timestamp())
        try:
            if now.timestamp() >= item['kickoff'] or gid in state['closed']:
                item['status'] = 'Started'
                continue
            ref = state['weeks'][week]
            if week not in schedules:
                name = ref['source']
                check(re.fullmatch('schedule-[a-f0-9]{32}',name))
                snap = nfl_schedule.replay(safe_path(data,'schedules/'+name))
                check(snap['raw_sha256'] == ref['digest'] and snap['completed_at'] == ref['at'])
                schedules[week] = snap
            snap = schedules[week]
            official, = [x for x in snap['rows'] if x['game_id'] == gid]
            current, = [x for x in ref['games'] if x['game_id'] == gid]
            check(all(official[x] == current[x] == g[x] for x in POINT))
            check(current['status'] == official['status'] == 'SCHEDULED'
                  and not current['final'] and current['phase'] in (None,'PREGAME'))
            forecast = k.aware(g['sheet_forecast'])
            check(forecast <= now and k.aware(snap['completed_at']) <= now)
            until = min(k.aware(g['kickoff']),
                        forecast + timedelta(seconds=board.GUARDS['forecast_seconds']),
                        k.aware(snap['started_at']) + timedelta(seconds=board.GUARDS['schedule_seconds']))
            if now >= until:
                item['status'] = 'Forecast or schedule stale'
                continue
            item['until'] = until.timestamp()
            item['staleAfter'] = stale_after(k.aware(g['kickoff']),now)
            row = state['latest'][gid]
            name, = {q['run'] for q in row['quotes'].values()}
            if name not in runs:
                runs[name] = load_run(root, name)
            routes = offers(g,row,runs[name],now)
            answers = {}
            for o in g['outcomes']:
                value = display(o,routes,now,until)
                if value:
                    answers[o['team']] = value
            item.update(status='Scheduled', answers=answers, until=until.timestamp(),
                        forecast=display_time(g['sheet_forecast']))
        except BAD:
            continue
    return dict(at=now.timestamp(), checked=now.astimezone(ZoneInfo('America/Chicago')).strftime('%I:%M:%S %p %Z'), items=items)
