"""Prospective paper portfolios. Derive entries from saved captures, never place orders."""
import json
import re
from collections import Counter
from decimal import Decimal as D
from functools import lru_cache
from html import escape
from pathlib import Path

import nfl_comparison_board as board
import nfl_forecast_import as source
import nfl_performance_sources as sources
import nfl_schedule as schedule
from nfl_board_view import dollars
from nfl_performance import Performance, instant
from nfl_wagers import table, pct
from performance_reader import date, page

RULES = dict(version='nfl-paper-v1', season=2026, thresholds=[5,10,15], opening=1000,
             stake=5, taker='0.07', screen='published-central-minus-sheet-total',
             selection='first-funded-best-offer-per-game', exit='official-final')
STAKE = D(RULES['stake'])
CAPITAL = D(RULES['opening'])
NAMES = dict(zip(RULES['thresholds'], 'ABC'))


def activate(root, at):
    """Deployment only. Refuse to change an existing start."""
    instant(at)
    path = Path(root)/'strategy'/'activation.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    record = dict(start=at, rules=RULES)
    if path.exists():
        raise FileExistsError(path)
    source.write_once(path,source.encode(dict(record, digest=source.digest(source.encode(record)))))


def activation(root, now):
    record = json.loads((root/'strategy'/'activation.json').read_bytes())
    checksum = record.pop('digest')
    start = instant(record['start'])
    if source.digest(source.encode(record)) != checksum or record['rules'] != RULES or start > now:
        raise ValueError('Invalid paper start')
    return start


def fingerprint(folder):
    if not folder.is_dir() or folder.is_symlink():
        raise ValueError('Missing or aliased comparison')
    files = []
    for path in sorted(folder.rglob('*')):
        if path.is_symlink():
            raise ValueError('Aliased comparison input')
        if path.is_file():
            files.append((str(path.relative_to(folder)), source.digest(path.read_bytes())))
    return tuple(files)


@lru_cache(maxsize=192)
def checked_board(folder, identity):
    """Reuse only a successful replay, after rehashing the entire input tree."""
    data = board.replay(folder, check_html=False)
    if fingerprint(folder) != identity:
        raise ValueError('Comparison changed during replay')
    return {k:v for k,v in data.items() if k != 'activity'}


def captures(root, extra, start, now, counts):
    """Only completed weekly boards from recorded refresh attempts, including partial batches."""
    for store, sub, field in [(root,'refreshes','at'), (extra,'attempts','started_at')]:
        if store is None:
            continue
        for path in sorted((store/sub).glob('*/started.json')):
            began = instant(json.loads(path.read_bytes())[field])
            if began < start or began > now:
                continue
            ends = [path.parent/name for name in ('complete.json','partial.json','failed.json')
                    if (path.parent/name).is_file()]
            if not ends:
                counts['unfinished'] += 1
                continue
            if len(ends) != 1:
                raise ValueError('Conflicting receipts')
            receipt = json.loads(ends[0].read_bytes())
            if ends[0].name == 'failed.json':
                counts['failed'] += 1
                continue
            if sub == 'attempts':
                if receipt['state'] != 'complete' or receipt['attempt'] != path.parent.name:
                    raise ValueError('Comparison attempt mismatch')
                items, end = [receipt], instant(receipt['completed_at'])
            else:
                items, end = receipt['completed'], instant(receipt['at'])
                counts['failed'] += len(receipt['failures']) + len(receipt.get('pending_dates', []))
            if end > now:
                continue
            for item in items:
                name = item['board']
                if not re.fullmatch('board-[0-9a-f]{32}', name):
                    raise ValueError('Bad board identifier')
                folder = store/'boards'/name
                data = checked_board(folder, fingerprint(folder))
                if data['week'] != item['week']:
                    raise ValueError('Week mismatch')
                if data['season'] != RULES['season']:
                    continue
                if not began <= instant(data['capture_started_at']) <= instant(data['generated_at']) <= end:
                    raise ValueError('Board chronology')
                yield name, data


def simulate(boards, start, now):
    entries, seen, observed, identities, slots = {}, set(), set(), {}, {}
    counts = Counter()
    newest = None
    for name, data in sorted(boards, key=lambda pair:instant(pair[1]['generated_at'])):
        when = instant(data['generated_at'])
        if not start <= instant(data['capture_started_at']) <= when <= now:
            continue
        newest = when
        counts['boards'] += 1
        if data.get('forecast_time_basis'):
            counts['proxy'] += 1
            continue
        verified = instant(data['forecast_verified_at'])
        if not instant(data['forecast_updated_at']) <= verified <= instant(data['capture_started_at']):
            raise ValueError('Forecast chronology')
        for g in data['games']:
            gid = g['game_id']
            identity = (g['week'],g['away'],g['home'])
            if identities.setdefault(gid,identity) != identity or slots.setdefault(identity,gid) != gid:
                raise ValueError('Game identity conflict')
            if not g['kickoff'] or when >= instant(g['kickoff']) or g['status'] != 'SCHEDULED':
                continue
            seen.add(gid)
            for outcome in g['outcomes']:
                offer = outcome['best']
                if not offer or not offer['usable']:
                    continue
                qt = instant(offer['book_received_at'])
                if not instant(data['capture_started_at']) <= qt <= when:
                    raise ValueError('Quote chronology')
                observed.add(gid)
                price = D(offer['cost']['price'])
                edge = D(outcome['payout']['central']) - D(offer['cost']['total'])
                if edge < D('.05'):
                    continue
                if not 0 < price < 1:
                    raise ValueError('Invalid price')
                quantity = STAKE / (price + D(RULES['taker'])*price*(1-price))
                if D(offer['quantity']) < quantity:
                    counts['thin'] += 1
                    continue
                for threshold in NAMES:
                    if edge*100 < threshold:
                        continue
                    key = threshold, gid
                    row = dict(id=gid, identity=identity, team=outcome['team'], price=price,
                               quantity=quantity, edge=edge, at=when, quote=qt, board=name,
                               contract=offer['side'].upper()+' '+offer['yes_team'], net=None,
                               ticker=offer['ticker'], value=D(outcome['payout']['central']))
                    if key in entries:
                        prior = entries[key]
                        if prior['at']==when and any(prior[k]!=row[k] for k in row if k!='board'):
                            raise ValueError('Ambiguous first offer')
                        continue
                    entries[key] = row
    counts.update(games=len(observed),unpriced=len(seen-observed))
    return entries, counts, newest


def observations(root, extra, weeks, start, now):
    # Both comparison stores and later Performance schedule captures can supply official finals.
    season = RULES['season']
    newest = {}
    for store in (root, extra):
        if store is None:
            continue
        for path in (store/'schedules').glob('*/receipt.json'):
            rec = json.loads(path.read_bytes())
            if rec.get('week') not in weeks or rec.get('season') != season:
                continue
            at = instant(rec['completed_at'])
            if not start <= at <= now or rec.get('error'):
                continue
            key = (store,rec['week'])
            if key not in newest or at > newest[key][0]:
                newest[key] = (at,[path])
            elif at == newest[key][0]:
                newest[key][1].append(path)
    for at, paths in newest.values():
        for path in paths:
            saved = schedule.replay(path.parent)
            raw = (path.parent/'source.html').read_bytes()
            if source.digest(raw)!=saved['raw_sha256']:
                raise ValueError('Schedule changed')
            yield at, saved['rows'], sources.outcomes(raw,season,saved['week'],outcome_rule=sources.OVERTIME_OUTCOME_RULE)
    if (root/'performance'/'activation.json').exists():
        engine = Performance(root/'performance')
        remaining = set(weeks)
        for event in reversed(engine.events()):
            p = event['payload']
            at = instant(event['at'])
            if (event['kind']=='schedule' and p['season']==season and p['week'] in remaining
                    and start <= at <= now):
                saved = engine.decode(event,outcome_rule=sources.OVERTIME_OUTCOME_RULE)
                if not saved.get('error'):
                    remaining.discard(p['week'])
                    yield instant(saved['completed_at']),saved['rows'],saved['outcomes']


def settle(entries, observations):
    latest = {}
    for at, games, outcomes in observations:
        for game in games:
            gid = game['game_id']
            out = outcomes[gid]
            item = ((game['week'],game['away'],game['home']),out.get('state'),
                    out.get('home_score'),out.get('away_score'),out.get('start'))
            if gid not in latest or at > latest[gid][0]:
                latest[gid] = at,item
            elif at == latest[gid][0] and item != latest[gid][1]:
                raise ValueError('Conflicting outcomes')
    for row in entries.values():
        row['net'] = None
        if row['id'] not in latest:
            continue
        at,(identity,state,home,away,started) = latest[row['id']]
        if identity != row['identity'] or (started and instant(started)<=row['at']):
            raise ValueError('Game identity or start requires review')
        if state!='final' or at<=row['at']:
            continue
        winner = identity[2] if home>away else identity[1]
        rate = D('.5') if home==away else D(int(row['team']==winner))
        row.update(net=row['quantity']*rate-STAKE, result='Tie' if home==away else 'Win' if rate else 'Loss')


def totals(rows):
    closed = [r for r in rows if r['net'] is not None]
    profit = sum((r['net'] for r in closed),D(0))
    pending = len(rows)-len(closed)
    cash = CAPITAL+profit-pending*STAKE
    if cash<0 or len(rows)>CAPITAL/STAKE:
        raise ValueError('Portfolio limit exceeded')
    return dict(profit=profit, closed=len(closed), pending=pending, cash=cash,
                roi=profit/(len(closed)*STAKE) if closed else None)


def dashboard(entries, counts, latest, start):
    body = '<section class="panel"><h2>Strategy Performance · 2026 NFL</h2>'
    body += '<p>Paper portfolios since '+date(start.isoformat())+' · $1,000 each · $5 per game · No real orders</p>'
    if latest is None:
        body += '<p class="notice">Tracking is active. Waiting for the first saved price capture. <a href="/">Refresh Bet Sheet</a> to capture offers.</p>'
    else:
        body += '<p>Latest saved comparison · '+date(latest.isoformat())+'</p>'
    if counts['failed'] or counts['unfinished'] or counts['unpriced'] or counts['proxy'] or counts['thin']:
        body += ('<p class="notice">Coverage limits · %s failed or missing updates · %s unfinished attempts · '
                 '%s games without prices · %s boards without confirmed publication times · %s qualifying offers too small for $5</p>'
                 % tuple(counts[k] for k in ('failed','unfinished','unpriced','proxy','thin')))
    body += '<p class="muted">%s saved weekly boards · %s distinct games priced. Only offers captured during refreshes are monitored.</p>' % (counts['boards'],counts['games'])
    cells, ledgers = [], ''
    for threshold, letter in NAMES.items():
        rows = sorted([row for (t,_),row in entries.items() if t==threshold],key=lambda r:r['at'],reverse=True)
        info = totals(rows)
        cells.append([f'<a href="#book-{letter}"><b>{letter} · {threshold}¢+</b></a>',str(len(rows)),
                      str(info['pending']),str(info['closed']),dollars(STAKE*info['pending']),
                      dollars(info['cash']),dollars(info['profit'],True),pct(info['roi'])])
        ledgers+=f'<section class="panel" id="book-{letter}"><h2>Portfolio {letter} · {threshold}¢ or more</h2>'
        if not rows:
            ledgers+='<p class="muted">No qualifying entries yet.</p>'
        else:
            lines=[]
            for row in rows:
                week,away,home=row['identity']
                detail=escape(row['ticker']+' · '+row['board']+' · '+row['quote'].isoformat())
                lines.append([escape(f'W{week} · {away} at {home}')+'<small>'+date(row['at'].isoformat())+'</small>',
                              '<b>'+escape(row['team'])+'</b><small>'+escape(row['contract'])+'</small>',
                              f"{row['value']*100:.2f}¢",f"{row['price']*100:.2f}¢",f"+{row['edge']*100:.2f}¢",
                              f"{row['quantity']:.3f}",row.get('result','Open'),
                              dollars(row['net'],True) if row['net'] is not None else '—',
                              '<details><summary>Source</summary><small style="overflow-wrap:anywhere">'+detail+'</small></details>'])
            ledgers+=table(['Game / entry','Pick','ELWAY','Ask','Edge','Contracts','Result','Net','Audit'],lines)
        ledgers+='</section>'
    body+=table(['Portfolio','Entries','Open','Settled','At risk','Cash','Realized net','ROI'],cells)
    body+='<p>ROI uses settled stakes only. Cash excludes open stakes. Each account starts independently.</p>'
    body+='''<details><summary>How entries and fees work</summary>
<p>Each portfolio takes its first qualifying saved offer before kickoff, once per game. The same game can enter multiple portfolios at different prices. No early sales, live wagers or combos.</p>
<p>We compare the unrounded ELWAY contract value with the Bet Sheet price including its estimated one-contract fee. A $5 simulated purchase uses fractional contracts and the 7% quadratic taker fee, without fill rounding. We require enough displayed quantity. Actual fills may differ.</p>
<p>Only verified publisher times qualify. Regular Bet Sheet and comparison-only captures count from activation onward. Saved NFL finals settle wins at $1, losses at $0 and ties at 50¢ per contract. Games without confirmed results stay open. Reload after a refresh to see changes.</p></details></section>'''
    return body+ledgers


def render(root, extra=None):
    try:
        now=instant(source.now())
        start=activation(root,now)
        counts=Counter()
        entries, stats, latest=simulate(captures(root,extra,start,now,counts),start,now)
        counts.update(stats)
        if entries:
            weeks={r['identity'][0] for r in entries.values()}
            settle(entries,observations(root,extra,weeks,start,now))
        body=dashboard(entries,counts,latest,start)
    except Exception:
        import traceback
        traceback.print_exc()
        body='<section class="panel"><h2>Strategy Performance unavailable</h2><p class="notice">Saved inputs or activation could not be verified. Totals are withheld pending review.</p></section>'
    return page('nfl',body,'strategy')
