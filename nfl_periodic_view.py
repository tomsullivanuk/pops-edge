"""Read-only operations and separate market observations for the NFL page."""
from html import escape
import time
from collections import defaultdict
from datetime import datetime
import json
from zoneinfo import ZoneInfo

import retrieve_kalshi_nfl as k
from performance_reader import safe_path

CT = ZoneInfo('America/Chicago')
END = datetime(2027, 2, 22, tzinfo=CT)


def read(path):
    return json.loads(path.read_bytes())


def cadence(seconds):
    for limit,minutes in [(0,0),(10800,5),(86400,15),(259200,30),(604800,60)]:
        if seconds<=limit:return minutes
    return 360



PLAN={
 'NFL collector':('Every 5 min',660),
 'NFL schedule':('Twice daily · hourly on game days',0),
 'NFL discovery':('Once per due cycle',0),
 'NFL prices':('5 min to 6 hours',0),
 'NFL results':('Every 15 min · daily review',0)}
LABEL={'schedule':'NFL schedule','discovery':'NFL discovery','prices':'NFL prices','results':'NFL results','correction':'NFL results'}

def ops(data,rows,cut):
    root=safe_path(data,'periodic-v1')
    health_path = safe_path(root, 'health.json')
    if health_path.exists():
        health = read(health_path)
        rows['NFL collector'].append((k.aware(health['at']).timestamp(),None,health['state'],health['note']))
    for path in safe_path(root, 'runs').glob('*/receipt.json'):
        run=read(safe_path(root,path.relative_to(root)))
        at=k.aware(run['start']).timestamp()
        if at<cut:continue
        for label in set(LABEL.values()):
            calls=[c for c in run['calls'] if LABEL[c['kind']]==label]
            problems=[reason for source,reason in run['issues'] if
                (source.startswith('Kalshi ') and source!='Kalshi discovery' and label=='NFL prices') or
                (source=='Kalshi discovery' and label=='NFL discovery') or
                (source.startswith('NFL.com') and reason=='Unresolved official result' and label=='NFL results') or
                (source.startswith('NFL.com') and reason!='Unresolved official result' and label in ('NFL schedule','NFL results') and calls) or
                (source.startswith('Performance') and label=='NFL results')]
            if not calls and not problems:continue
            held=sum(bool(c.get('local_hold')) for c in calls)
            failed=sum(c['status']!=200 for c in calls if not c.get('local_hold'))
            note=f'{failed} request failures · '+(f'{held} local holds · ' if held else '')+(' / '.join(problems[:3]) if problems else path.parent.name[:15])
            rows[label].append((at,len(calls)-held,'Review' if problems or failed or held else 'OK',note))

def kind(q):
    return ' · Title' if q.get('ticker','').startswith(('KXSB-', 'KXNFLAFCCHAMP-', 'KXNFLNFCCHAMP-')) else ''

def stamp(value):
    return k.aware(value).astimezone(CT).strftime('%b %d %I:%M %p') if value else 'TBD'

def stale_after(kickoff, now):
    """Seconds of age allowed at the current polling tier, including grace."""
    return 60 * (cadence((kickoff - now).total_seconds()) + 5)


def quote_label(received, kickoff, now):
    age = (now-received).total_seconds()
    if age < 0 or received >= kickoff:
        return 'Invalid'
    if now >= kickoff:
        return 'Archived'
    if age < 300:
        return 'Current'
    return 'Recent' if age <= stale_after(kickoff, now) else 'Stale'


def market_page(data,now=None):
    now=now or k.aware(k.utc())
    root=safe_path(data,'periodic-v1')
    s=read(safe_path(root,'state.json'))
    out=[]
    warning=''
    if k.aware(s['last']) > now:
        raise ValueError('Future collector observation')
    if now>=END:
        warning='<p>2026 season collection has ended.</p>'
    elif (now-k.aware(s['last'])).total_seconds()>660:
        warning='<p><strong>Collection overdue. Check Operations before using these prices.</strong></p>'
    if s.get('last_issues'):
        warning+='<p>Some checks need review. See Operations for details.</p>'
    for record in s['weeks'].values():
        for game in record['games']:
            gid=game['game_id']
            t=game['kickoff']
            closing=s['closed'].get(gid)
            last=s['latest'].get(gid)
            quotes=last['quotes'] if last and all(last['game'][x]==game[x] for x in ('home','away','kickoff')) else {}
            def price(team):
                q=quotes.get(team)
                if not q:return '—'
                label=quote_label(k.aware(q['received']), k.aware(t), now) if t else 'Invalid'
                if label=='Invalid':return label
                return f"{q['bid']} / {q['ask']} · {label} · {stamp(q['received'])}{kind(q)}"
            closing_text='Pending'
            if closing:
                q=closing['quote']
                if closing['game']['kickoff']!=t:closing_text='Review schedule'
                else:closing_text=f"{q['midpoint']} · {stamp(q['received'])}{kind(q)}" if q else 'Missing'
            result=game['result']
            score=f"{result['away_score']}–{result['home_score']}" if game['final'] else '—'
            cells=[game['week'],stamp(t),game['away']+' at '+game['home'],price(game['away']),price(game['home']),closing_text,score]
            out.append((bool(closing),t or 'Z','<tr>'+''.join('<td>'+escape(str(x))+'</td>' for x in cells)+'</tr>'))
    return ("""<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width, initial-scale=1"><title>NFL prices | Pops’ Edge</title><style>
body{background:#f3f6f9;color:#102b48;font:15px/1.5 system-ui;margin:3%}a{color:#066537}table{border-collapse:collapse;width:100%;background:white}th{background:#0b2341;color:white;text-align:left}th,td{padding:12px;border-bottom:1px solid #dce4ec}section{overflow:auto}h1{margin-bottom:0}</style>
<nav><a href="/">NFL Bet Sheet</a> · <a href="/performance/nfl">Performance</a> · <a href="/operations">Operations</a></nav>
<h1>Scheduled NFL prices</h1>"""+warning+"""<p>Last check """+stamp(s['last'])+""" CT · YES bid / ask in dollars before fees. Each team has its own contract. The Bet Sheet checks these prices every minute. Manual refresh requires enabled NFL actions.</p><p>Current for five minutes, then Recent until the polling interval plus five minutes has passed. Stale means overdue. Refresh this page to check again.</p>
<p>Playoff matchups appear as NFL.com confirms them, through Super Bowl LXI. “Title” marks a championship-winner contract used for confirmed finalists when no matching game contracts are found.</p>
<p>Close is the last valid scheduled home YES midpoint in the final ten minutes before kickoff. Missing includes games before tracking started. ELWAY comparisons are unchanged.</p>
<section><table><thead><tr><th>Week / round</th><th>Kickoff CT</th><th>Game</th><th>Away YES</th><th>Home YES</th><th>Close</th><th>Final</th></tr></thead><tbody>"""+
    ''.join(x[2] for x in sorted(out))+"""</tbody></table></section></html>""").encode()


def operations(data, now=None):
    """Summarize only retained NFL receipts. Never start the monitor."""
    now = time.time() if now is None else now
    rows = defaultdict(list)
    warning = ''
    try:
        ops(data, rows, now - 7*86400)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        warning = '<p role="alert">Incomplete NFL operations records. Counts may be partial.</p>'
    body = []
    for name, (schedule, limit) in PLAN.items():
        events = sorted(rows[name], key=lambda event: event[0], reverse=True)
        at, _, status, note = events[0] if events else (0, None, 'Unknown', 'No saved observation')
        if at > now:
            status, note = 'Invalid', 'Future observation'
        elif at and limit and now-at > limit:
            status = 'Overdue · ' + str(status)
        calls = [n for t,n,_,_ in events if n is not None and 0 <= now-t <= 86400]
        cells = [name, status, datetime.fromtimestamp(at, CT).isoformat() if at else '—',
                 schedule, sum(calls) if calls else '—', note]
        body.append('<tr>'+''.join('<td>'+escape(str(value))+'</td>' for value in cells)+'</tr>')
    return ("""<!doctype html><html lang="en"><meta charset="utf-8"><title>Operations</title>
<nav><a href="/">NFL Bet Sheet</a> · <a href="/nfl/markets">Scheduled NFL prices</a></nav>
<h1>Operations</h1><p>Saved NFL records only. No live health check, notifications or recovery.
Other sports and job supervision are unavailable in this reader.</p>""" + warning +
            """<table><thead><tr><th>Source</th><th>Status</th><th>Last observation (CT)</th>
<th>Schedule</th><th>Recorded calls · 24h</th><th>Details</th></tr></thead><tbody>""" +
            ''.join(body) + '</tbody></table></html>').encode()
