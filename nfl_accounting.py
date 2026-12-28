"""Paired immutable activity/P&L imports, independent of quote and research capture."""
import csv
import io
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from datetime import timezone
import nfl_forecast_import as source
from retrieve_kalshi_nfl import aware

D = Decimal
PNL_FIELDS = {'subtrader_id', 'type', 'quantity_fp', 'market_ticker', 'side',
              'entry_price_dollars', 'exit_price_dollars', 'open_fees_dollars',
              'close_fees_dollars', 'realized_pnl_without_fees_dollars',
              'realized_pnl_with_fees_dollars', 'open_timestamp', 'close_timestamp'}


def rows(raw, required):
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    if len(reader.fieldnames or []) != len(set(reader.fieldnames or [])) or not required.issubset(reader.fieldnames or []):
        raise ValueError('Incorrect CSV columns; select All Activity and realized P&L exports')
    result = list(reader)
    if any(None in r or None in r.values() for r in result):
        raise ValueError('Incomplete CSV row')
    return result


def number(value, signed=False):
    n = D(value)
    if not n.is_finite() or (not signed and n < 0):
        raise ValueError('Invalid accounting amount')
    return n


def second(value):
    return aware(value).astimezone(timezone.utc).replace(microsecond=0).isoformat()


def split_opening(activity, ticker, matches, quantity, fee, price):
    """Require one filled order and a unique full fill. Never break ties by row order."""
    trades = [trade for _, trade in matches]
    stamps = {r['Original_Date'] for r in trades}
    ids = {r.get('Market_Id') for r in trades}
    if len(stamps) != 1 or len(ids) != 1 or not all(ids):
        return []
    orders = [r for r in activity if r['type'] == 'Order' and r['Market_Ticker'] == ticker
              and r['Original_Date'] in stamps and r.get('Market_Id') in ids]
    if (len(orders) != 1 or orders[0].get('Status') != 'Filled'
            or not orders[0].get('Filled') or not orders[0].get('Remaining')
            or number(orders[0]['Remaining']) != 0
            or number(orders[0]['Filled']) != sum(number(r['Amount_In_Dollars']) for r in trades)):
        return []
    return [(i, r) for i, r in matches
            if number(r['Amount_In_Dollars']) == quantity
            and number(r['Price_In_Cents']) / 100 == price
            and number(r['Fee_In_Dollars']) <= fee < number(r['Fee_In_Dollars']) + D('.01')]


def _balanced_sale(row, lots):
    """Both gross legs can remain on the zero-payout event after a verified sale."""
    if not lots or any(lot['kind'] != 'sale' for lot in lots):
        return False
    yes = row.get('Yes_Contracts_Owned', '').strip()
    no = row.get('No_Contracts_Owned', '').strip()
    if not yes or not no or row.get('Result', '').lower() not in ('yes', 'no'):
        return False
    sold = sum((D(lot['quantity']) for lot in lots), D(0))
    return number(yes) == number(no) == sold and number(row['Profit_In_Dollars']) == 0


def reconcile(activity_raw, pnl_raw, at, *, ticker_prefix='KXNFLGAME-'):
    """Accept only complete, uniquely corroborated closed ticker histories.

    Partial or ambiguous histories remain review items, never inferred holdings.
    P&L lots may share an execution, but must partition its complete quantity.
    """
    from nfl_activity import REQUIRED
    activity = rows(activity_raw, REQUIRED)
    pnl = rows(pnl_raw, PNL_FIELDS)
    groups = defaultdict(list)
    for i, r in enumerate(pnl, 2):
        if r['market_ticker'].startswith(ticker_prefix):
            groups[r['market_ticker']].append((i, r))
    accounts = {r['subtrader_id'] for _, rs in groups.items() for _, r in rs}
    if len(accounts) > 1:
        raise ValueError('Use a realized P&L export for one account')
    accepted, issues = [], []
    for ticker, records in sorted(groups.items()):
        try:
            trades = [r for r in activity if r['Market_Ticker'] == ticker and r['type'] == 'Trade']
            settlements = [r for r in activity if r['Market_Ticker'] == ticker and r['type'] == 'Settlement']
            if any(aware(r['Original_Date']) > aware(at) for r in trades + settlements):
                raise ValueError('Future activity timestamp')
            if len(settlements) > 1:
                raise ValueError('Duplicate or conflicting settlement records')
            if len({json.dumps(r, sort_keys=True) for r in trades}) != len(trades):
                raise ValueError('Duplicate activity trades')
            if len({json.dumps(r, sort_keys=True) for _, r in records}) != len(records):
                raise ValueError('Duplicate P&L lots without unique identifiers')
            used = defaultdict(lambda: dict(quantity=D(0), fees=D(0)))
            lots = []
            for rownum, r in records:
                if r['type'] != 'trade' or r['side'] not in ('yes', 'no') or not r['subtrader_id']:
                    raise ValueError('Unsupported P&L record')
                q, entry, exit_price, opening_fee, closing_fee = [number(r[k]) for k in
                    ('quantity_fp', 'entry_price_dollars', 'exit_price_dollars', 'open_fees_dollars', 'close_fees_dollars')]
                if q <= 0 or entry > 1 or exit_price > 1:
                    raise ValueError('Invalid quantity or contract price')
                opened, closed = second(r['open_timestamp']), second(r['close_timestamp'])
                if aware(opened) > aware(closed) or aware(closed) > aware(at):
                    raise ValueError('Invalid or future position timestamps')
                gross = q * (exit_price - entry)
                net = gross - opening_fee - closing_fee
                if gross != number(r['realized_pnl_without_fees_dollars'], True) or net != number(r['realized_pnl_with_fees_dollars'], True):
                    raise ValueError('Reported realized profit does not reconcile')
                def execution(timestamp, direction, price, fee, role):
                    matches = [(i, t) for i, t in enumerate(trades)
                               if second(t['Original_Date']) == timestamp and t['Direction'].lower() == direction]
                    if len(matches) > 1 and role == 'opening' and ticker.startswith('KXNFLGAME-'):
                        matches = split_opening(activity, ticker, matches, q, fee,
                                                price if direction == 'yes' else 1 - price)
                    if len(matches) != 1:
                        raise ValueError('Missing or ambiguous ' + role + ' execution')
                    index, trade = matches[0]
                    # This activity format quotes the YES leg for both directions.
                    yes_price = number(trade['Price_In_Cents']) / 100
                    expected = yes_price if r['side'] == 'yes' else 1 - yes_price
                    if price != expected:
                        raise ValueError('Activity and P&L execution prices differ')
                    used[index]['quantity'] += q
                    used[index]['fees'] += fee
                execution(opened, r['side'], entry, opening_fee, 'opening')
                matching_settlement = [s for s in settlements if second(s['Original_Date']) == closed]
                if matching_settlement:
                    s = matching_settlement[0]
                    if s['Result'].lower() not in ('yes', 'no'):
                        raise ValueError('Unsupported settlement result')
                    if exit_price != (D(1) if s['Result'].lower() == r['side'] else D(0)) or closing_fee != 0:
                        raise ValueError('Settlement price or fee does not reconcile')
                    kind = 'settlement'
                else:
                    execution(closed, 'no' if r['side'] == 'yes' else 'yes', exit_price, closing_fee, 'closing')
                    kind = 'sale'
                lots.append(dict(row=rownum, side=r['side'], quantity=str(q), entry=str(entry), exit=str(exit_price),
                                 opened=opened, closed=closed, kind=kind, cost=str(q*entry),
                                 opening_fee=str(opening_fee), closing_fee=str(closing_fee),
                                 proceeds=str(q*exit_price), profit=str(net)))
            if set(used) != set(range(len(trades))):
                raise ValueError('Trade history includes unpaired or still-open executions')
            for i, t in enumerate(trades):
                if used[i]['quantity'] != number(t['Amount_In_Dollars']):
                    raise ValueError('Partial or overlapping position quantities need review')
                # Recent Activity truncates fee precision; P&L retains allocation precision.
                fee = number(t['Fee_In_Dollars'])
                if not fee <= used[i]['fees'] < fee + D('.01'):
                    raise ValueError('Activity and P&L fees do not reconcile')
            # A losing leg pays zero regardless of size. Only lots still held
            # at settlement contribute to the optional side-specific balances.
            if settlements and not _balanced_sale(settlements[0], lots):
                for side in ('yes', 'no'):
                    reported = settlements[0].get(side.title() + '_Contracts_Owned', '').strip()
                    if reported:
                        held = sum((D(lot['quantity']) for lot in lots
                                    if lot['kind'] == 'settlement' and lot['side'] == side), D(0))
                        if number(reported) != held:
                            raise ValueError(f'Settlement {side.upper()} quantity differs from reconciled positions')
            settlement_proceeds = sum((D(l['proceeds']) for l in lots if l['kind'] == 'settlement'), D(0))
            if settlements and number(settlements[0]['Profit_In_Dollars']) != settlement_proceeds:
                raise ValueError('Settlement amount differs from reconciled positions')
            if settlements and any(aware(l['closed']) > aware(settlements[0]['Original_Date']) for l in lots):
                raise ValueError('Position closes after market settlement')
            accepted.append(dict(ticker=ticker, account=next(iter(accounts)), lots=lots))
        except (ValueError, ArithmeticError, KeyError) as exc:
            issues.append(dict(ticker=ticker, reason=str(exc)))
    # Tickers outside the realized window skip the execution checks above.
    # Check exact duplicate trades before classifying a clean trade-only notice.
    unpaired = defaultdict(set)
    duplicates = set()
    for row in activity:
        ticker = row['Market_Ticker']
        if ticker in groups or not ticker.startswith(ticker_prefix) or row['type'] not in ('Trade', 'Settlement'):
            continue
        seen = unpaired[ticker]
        if row['type'] == 'Trade':
            signature = tuple(row.items())
            if signature in seen:
                duplicates.add(ticker)
            seen.add(signature)
    for ticker in sorted(unpaired):
        reason = ('Duplicate activity trades' if ticker in duplicates else
                  'No closed position in selected P&L window; open balance unconfirmed')
        issues.append(dict(ticker=ticker, reason=reason))
    return accepted, issues


def save(root, activity, pnl, at):
    accepted, issues = reconcile(activity, pnl, at)
    identity = source.digest(activity + b'\0' + pnl)
    folder = Path(root) / 'accounting' / identity
    receipt = dict(schema='nfl-accounting-v1', imported_at=at,
                   activity_sha256=source.digest(activity), pnl_sha256=source.digest(pnl))
    source.write_once(folder/'activity.csv', activity)
    source.write_once(folder/'pnl.csv', pnl)
    if not (folder/'complete.json').exists():
        source.write_once(folder/'complete.json', source.encode(receipt))
    return dict(positions=sum(len(r['lots']) for r in accepted), issues=issues)


def ledger_key(ticker):
    """Only complete Jacksonville spellings on NFL moneylines share a ledger key."""
    if 'JAC' not in ticker:
        return ticker
    match = re.fullmatch(r'(KXNFLGAME-[0-9]{2}[A-Z]{3}[0-9]{2})(JAC[A-Z]{2,3}|[A-Z]{2,3}JAC)-([A-Z]{2,3})', ticker)
    if not match:
        return ticker
    prefix, teams, yes = match.groups()
    away, home = (teams[:3], teams[3:]) if teams.startswith('JAC') else (teams[:-3], teams[-3:])
    from nfl_schedule import NAMES
    other = home if away == 'JAC' else away
    if other not in NAMES or other == 'JAX' or yes not in (away, home):
        return ticker
    return prefix + teams.replace('JAC', 'JAX') + '-' + ('JAX' if yes == 'JAC' else yes)


def check_settlements(events, lots):
    """Check every observed event against the union, even outside the P&L window."""
    held = Counter()
    proceeds = D(0)
    for lot in lots:
        if lot['kind'] == 'settlement':
            held[lot['side']] += D(lot['quantity'])
            proceeds += D(lot['proceeds'])
    if not events:
        return
    last_close = max(aware(lot['closed']) for lot in lots)
    settlement_times = {lot['closed'] for lot in lots if lot['kind'] == 'settlement'}
    previous = None
    for row, imported_at in events:
        when = aware(row['Original_Date'])
        result = row['Result'].lower()
        if when > imported_at or result not in ('yes', 'no'):
            raise ValueError('Invalid settlement time or result')
        if previous and previous != (when, result):
            raise ValueError('Conflicting settlement times or results')
        previous = when, result
        if number(row['Profit_In_Dollars']) != proceeds or held[result] != proceeds:
            raise ValueError('Settlement proceeds disagree with saved closes')
        if not _balanced_sale(row, lots):
            for side in ('yes', 'no'):
                reported = row.get(side.title() + '_Contracts_Owned', '').strip()
                if reported and number(reported) != held[side]:
                    raise ValueError('Settlement quantity disagrees with saved closes')
        if last_close > when or settlement_times - {second(row['Original_Date'])}:
            raise ValueError('Settlement time disagrees with saved closes')


def load(root, games, now, *, coverage=None):
    """Union closed lots across windows; conflicting observations never win by order."""
    variants = defaultdict(dict)
    capacities = defaultdict(lambda: D(0))
    issues, pending = [], {}
    pairs = set()
    verified_settlements = {}
    missing_closes = []
    events = defaultdict(list)
    market_ids = defaultdict(set)
    aliases = defaultdict(set)
    unidentified = set()
    for path in sorted((Path(root)/'accounting').glob('*/complete.json')):
        try:
            receipt = json.loads(path.read_text())
            if receipt['schema'] != 'nfl-accounting-v1':
                raise ValueError('Unknown accounting schema')
            if aware(receipt['imported_at']) > aware(now):
                continue
            a = (path.parent/'activity.csv').read_bytes()
            p = (path.parent/'pnl.csv').read_bytes()
            if source.digest(a) != receipt['activity_sha256'] or source.digest(p) != receipt['pnl_sha256']:
                raise ValueError('Accounting source fingerprint mismatch')
            records, warnings = reconcile(a, p, receipt['imported_at'])
            # A rolling export can lose a settlement while retaining all trades.
            # Compare complete multisets, including multiplicity and account.
            from nfl_activity import REQUIRED
            trades, pnl = defaultdict(list), defaultdict(list)
            orders = defaultdict(list)
            fills = defaultdict(Counter)
            trade_fields = sorted((REQUIRED - {'Market_Ticker'}) | {'Market_Id'})
            observed = aware(receipt['imported_at'])
            settlements = set()
            for row in rows(a, REQUIRED):
                ticker = row['Market_Ticker']
                if not ticker.startswith('KXNFLGAME-'):
                    continue
                if row['type'] == 'Order':
                    key = ticker, row['Original_Date'], row.get('Market_Id')
                    orders[key].append(tuple(row.get(k, '') for k in ('Status', 'Filled', 'Remaining')))
                if row['type'] not in ('Settlement', 'Trade'):
                    continue
                market = ledger_key(ticker)
                aliases[market].add(ticker)
                if row.get('Market_Id', '').strip():
                    market_ids[market].add(row['Market_Id'])
                elif row['type'] == 'Trade':
                    unidentified.add(market)
                if row['type'] == 'Settlement':
                    if market in settlements:
                        pending[market] = dict(ticker=ticker, reason='Duplicate settlement records')
                    settlements.add(market)
                    events[market].append((row, observed))
                elif row['type'] == 'Trade':
                    trades[ticker].append(tuple(row.get(k, '') for k in trade_fields))
                    fills[ticker][row['Original_Date'], row.get('Market_Id'), row['Direction'].lower()] += 1
            for row in rows(p, PNL_FIELDS):
                pnl[row['market_ticker']].append(tuple(row[k] for k in sorted(PNL_FIELDS - {'market_ticker'})))

            def signature_for(ticker):
                # Bind only the orders used to corroborate split executions.
                # Other orders may age out independently of these trades.
                split_orders = tuple(sorted(
                    (stamp, market or '', direction, tuple(sorted(orders[ticker, stamp, market])))
                    for (stamp, market, direction), count in fills[ticker].items()
                    if count > 1))
                return ledger_key(ticker), tuple(sorted(trades[ticker])), tuple(sorted(pnl[ticker])), split_orders

            pairs.add((receipt['activity_sha256'], receipt['pnl_sha256']))
            for warning in warnings:
                ticker = ledger_key(warning['ticker'])
                if (warning['reason'] == 'Missing or ambiguous closing execution'
                        and ticker not in settlements):
                    missing_closes.append((signature_for(warning['ticker']), observed, warning))
                    continue
                old = pending.get(ticker)
                if old is None or old['reason'].startswith('No closed position'):
                    pending[ticker] = warning
            for record in records:
                ticker = record['ticker']
                if any(lot['kind'] == 'settlement' for lot in record['lots']):
                    key = signature_for(ticker)
                    verified_settlements[key] = min(observed, verified_settlements.get(key, observed))
                market = ledger_key(ticker)
                grouped = defaultdict(list)
                openings = defaultdict(lambda: D(0))
                for lot in record['lots']:
                    key = (record['account'], market, lot['side'], lot['opened'], lot['closed'])
                    grouped[key].append({k:v for k,v in lot.items() if k != 'row'})
                    openings[key[:4]] += D(lot['quantity'])
                for key, quantity in openings.items():
                    capacities[key] = max(capacities[key], quantity)
                for key, lots in grouped.items():
                    signature = json.dumps(sorted(lots, key=lambda l:json.dumps(l, sort_keys=True)), sort_keys=True)
                    variants[key][signature] = dict(ticker=ticker, lots=lots, source=str(path.parent),
                        imported_at=receipt['imported_at'], account=record['account'])
        except (OSError, ValueError, KeyError, ArithmeticError) as exc:
            # An unreadable snapshot could contradict an older financial result.
            return [], [dict(reason='Accounting history unavailable: '+str(exc), source=str(path))]
    # Directory order is by digest. Only an earlier, fully verified settlement
    # can explain a missing close. Never reconstruct or replace a source row.
    for signature, observed, warning in missing_closes:
        if verified_settlements.get(signature, observed) >= observed:
            pending[signature[0]] = warning
    conflicts = {key[1] for key, values in variants.items() if len(values) != 1}
    allocated = defaultdict(lambda: D(0))
    for key, values in variants.items():
        if len(values) == 1:
            allocated[key[:4]] += sum((D(l['quantity']) for l in next(iter(values.values()))['lots']), D(0))
    conflicts.update(key[1] for key, q in allocated.items() if q > capacities[key])
    # Compare settlement-only exports after deduplication. A prior sale on
    # the same ticker is insufficient evidence that a later payout is covered.
    histories = defaultdict(list)
    for key, values in variants.items():
        if key[1] not in conflicts:
            histories[key[1]].extend(next(iter(values.values()))['lots'])
    for market, lots in histories.items():
        try:
            if len(market_ids[market]) > 1 or (len(aliases[market]) > 1 and market in unidentified):
                raise ValueError('Conflicting or unverified market identity across exports')
            check_settlements(events.get(market), lots)
        except (ValueError, ArithmeticError, KeyError) as exc:
            pending[market] = dict(ticker=market, reason='Accounting needs review: ' + str(exc))
    # A discrepant observation must not silently expose an older accepted amount.
    conflicts.update(t for t,w in pending.items() if not w['reason'].startswith('No closed position'))
    if len({key[0] for key in variants}) > 1:
        return [], [dict(reason='Accounting history contains multiple accounts')]
    result = []
    from nfl_activity import transaction_map
    contracts = transaction_map(games) if games is not None else None
    for key, values in sorted(variants.items()):
        if key[1] in conflicts:
            continue
        record = next(iter(values.values()))
        if contracts is None:  # Import status only, before schedule matching.
            result.extend(dict(lot, ticker=record['ticker']) for lot in record['lots'])
            continue
        match = contracts.get(record['ticker'])
        if not match:
            issues.append(dict(ticker=record['ticker'], reason='Accounting has no unique game match'))
            continue
        yes = match['yes_team']
        for lot in record['lots']:
            result.append(dict(**lot, ticker=record['ticker'], game_id=match['game_id'], yes_team=yes,
                               team=yes if lot['side']=='yes' else match['opponent'],
                               source=record['source'], imported_at=record['imported_at']))
    for ticker in sorted(conflicts):
        warning = pending.get(ticker)
        if warning and not warning['reason'].startswith('No closed position'):
            issues.append(warning)
        else:
            issues.append(dict(ticker=ticker, reason='Conflicting overlapping P&L lots; accounting needs review'))
    known = {ledger_key(r['ticker']) for r in result}
    issues.extend(w for ticker,w in pending.items() if ticker not in known and ticker not in conflicts)
    if coverage is not None:
        settled = {raw for market, names in aliases.items() if events.get(market) for raw in names}
        coverage.update(pairs=pairs, settled=settled)
    return result, issues


def latest_activity(root, now):
    """Return the most recent verified paired activity, for unpaired trade visibility."""
    candidates = []
    for path in (Path(root)/'accounting').glob('*/complete.json'):
        receipt = json.loads(path.read_text())
        if aware(receipt['imported_at']) <= aware(now):
            raw = (path.parent/'activity.csv').read_bytes()
            if source.digest(raw) != receipt['activity_sha256']:
                raise ValueError('Accounting activity fingerprint mismatch')
            candidates.append((receipt['imported_at'], receipt['activity_sha256'], raw))
    if not candidates:
        return None
    at = max(aware(c[0]) for c in candidates)
    newest = [c for c in candidates if aware(c[0]) == at]
    if len({c[1] for c in newest}) != 1:
        raise ValueError('Conflicting activity imports at the same timestamp')
    return newest[0][0], newest[0][2]


def purchase_key(row):
    return ledger_key(row['ticker']), row['side'], row['opened']


def summarize(rows):
    risk = sum((r['risk'] for r in rows), D(0))
    profit = sum((r['profit'] for r in rows), D(0))
    return risk, profit, profit/risk if risk else None


def purchases(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[purchase_key(r)].append(r)
    returns = [summarize(group)[2] for group in groups.values()]
    equal = sum(returns)/len(returns) if returns and None not in returns else None
    return len(groups), equal


def review_items(issues, coverage, games=None, now=None):
    # Future trade-only markets have no realized P&L yet. Never assume a holding.
    future = set()
    if games is not None:
        from nfl_activity import transaction_map
        kickoff = {g['game_id']: g.get('kickoff') for g in games}
        future = {t for t, m in transaction_map(games).items()
                  if aware(kickoff[m['game_id']]) > aware(now)}
    return [i for i in issues if not i.get('reason', '').startswith('No closed position')
            or i.get('ticker') in coverage.get('settled', set())
            or (games is not None and i.get('ticker') not in future)]
