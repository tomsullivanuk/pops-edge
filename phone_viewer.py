"""Loopback phone origin. No reader, network client, provider or action endpoints."""
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import re
import time
from zoneinfo import ZoneInfo

from phone_schema import GROUPS, SPORTS, MAX_BYTES, validate_games, check, load, stamp, validate

CT = ZoneInfo('America/Chicago')


def authorize(token, policy, keys, now):
    # Only a separately verified passkey-only Access policy can arm this origin.
    import jwt
    check(policy['passkey_only'] is True and policy['owner_only'] is True)
    check(re.fullmatch(r'https://[a-z0-9-]+\.cloudflareaccess\.com', policy['issuer']))
    check(re.fullmatch('[a-f0-9]{64}', policy['audience']))
    check(re.fullmatch(r'[^@\s]+@[^@\s]+', policy['email']))
    check(now - stamp(keys['updated'], now) < 21600 and keys['issuer'] == policy['issuer'])
    check(0 < len(token) <= 16384)
    header = jwt.get_unverified_header(token)
    check(header['alg'] == 'RS256' and isinstance(header['kid'], str) and header['kid'])
    key, = [k for k in keys['keys'] if k['kid'] == header['kid']]
    check(key['kty'] == 'RSA' and key.get('use', 'sig') == 'sig')
    public = jwt.PyJWK.from_dict(key, algorithm='RS256').key
    claims = jwt.decode(token, public, algorithms=['RS256'], issuer=policy['issuer'],
                        audience=policy['audience'],
                        options={'require': ['exp', 'iat', 'iss', 'aud', 'sub', 'email', 'type']})
    check(claims['type'] == 'app' and claims['email'] == policy['email'] and claims['sub'])
    check(claims['aud'] in (policy['audience'], [policy['audience']]))
    # Only the dedicated phone policy may opt into the longer reviewed session.
    # Never refresh, exchange, or extend an assertion at the origin.
    limit = policy.get('phone_session_seconds', 3600)
    check(type(limit) is int and limit in (3600, 43200))
    check(all(type(claims[k]) is int for k in ('exp', 'iat', 'nbf') if k in claims))
    check(0 < claims['exp'] - claims['iat'] <= limit and claims['iat'] <= now < claims['exp'])
    if 'nbf' in claims:
        check(claims['nbf'] <= now)


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f3f5f1;color:#102f33;font:16px -apple-system,system-ui,sans-serif}
main{max-width:38rem;margin:auto;padding:26px 16px 36px}header{background:#113b40;color:white;border-radius:20px;padding:22px}
small{font-size:.77rem;letter-spacing:.09em;font-weight:700}h1{font-size:1.8rem;margin:10px 0}
p{line-height:1.5;margin:6px 0}header p{color:#cfebe2;font-size:.91rem}
section{background:white;border:1px solid #dae3de;border-radius:18px;padding:0 16px;margin:16px 0}
h2{font-size:1.12rem;margin:16px 0}section div{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;border-top:1px solid #e5ebe8;padding:14px 0}
time{display:block;color:#53656b;font-size:.8rem;font-variant-numeric:tabular-nums;margin-top:3px}
b{font-size:.82rem;padding:6px 10px;border-radius:30px;background:#fff0d4;color:#794200}
.Healthy{background:#ddf5e9;color:#106042}.Unavailable{background:#edf0f2;color:#455764}
footer{font-size:.86rem;color:#52696b;line-height:1.5}strong{color:#ffdc91}
"""


def clock(value):
    return datetime.fromtimestamp(value, CT).strftime('%b %-d · %-I:%M %p %Z')


NAV_STYLE = """
body{background:#f4f7fa;color:#0b2341}main{max-width:60rem;padding:16px 12px}
header{background:#0b2341;border-radius:14px}header p{font-size:.85rem}
nav{display:flex;gap:4px;flex-wrap:wrap;margin:12px 0}
a{display:grid;place-items:center;min-height:44px;padding:0 9px;border-radius:9px;
background:white;color:#0b2341;text-decoration:none;font-weight:650;font-size:.88rem}
main>nav{position:sticky;top:0;background:#f4f7fa;padding:6px 0;z-index:1}
nav a{flex:1}
main:not(:has(article:target)) a[href="#NFL"],
main:has(article[id^="NCAA"]:target)>nav a[href="#NCAA"],
main:has(article[id^="MLB"]:target)>nav a[href="#MLB"],
main:has(article[id^="NFL"]:target)>nav a[href="#NFL"],
main:has(#Operations:target)>nav a[href="#Operations"]{background:#087440;color:white}a:focus-visible,summary:focus-visible{outline:3px solid #18a85b}
a:hover,nav a[aria-current],article:target>a{background:#0b2341;color:white}
article{display:none;scroll-margin-top:130px}article:target{display:block}
main:not(:has(article:target)) #NFL{display:block}
summary{padding:14px 0;cursor:pointer;font-weight:650}
details{border-top:1px solid #dae3de;padding-bottom:5px}
details p,aside{font-size:.9rem;line-height:1.5;color:#415872}
em{font-style:normal;color:#087440;font-weight:700}
@media(min-width:720px){.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;align-items:start}}
"""
TABS = ('Games','Performance','History')


def card(g):
    def pct(p):
        return '—' if p is None else f'{p*100:.2f}%'
    when = g['day'] or 'Date pending'
    m = g['minute']
    if m is not None:
        when += f' · {m//60%12 or 12}:{m%60:02d} {"PM" if m>=720 else "AM"} CT'
    kind = g['kind']
    final = g['final']
    line = f' · Final {final[0]}–{final[1]}' if final else ''
    price = {'Board':'Saved offer','Pregame':'Saved midpoint','Advance':'Saved midpoint'}.get(kind,'Kalshi')
    source = 'ELWAY' if kind in ('Report','Board') else 'COOPER'
    values = f'{price} {pct(g["market"])}'
    if kind not in ('Regular','Postseason'):
        values = f'{source} {pct(g["model"])} · ' + values
    return (f'<details><summary>{g["away"]} vs {g["home"]}{line}'
            f'<time>{when} · {kind}</time></summary><p>Second listed · {g["home"]}</p>'
            f'<p>{values}</p></details>')


def panels(sport, part):
    games, history = [], []
    if part:
        for g in part['rows']:
            if g['kind'] not in ('Report','History'):
                games.append(g)
            if g['kind'] in ('Regular','Postseason','Report','History'):
                history.append(g)
    games.sort(key=lambda g: (g['day'] or '',g['minute'] or 0),reverse=sport=='MLB')
    for tab in TABS:
        key = sport if tab=='Games' else sport+tab
        yield f'<article id="{key}"><h2>{sport} · {tab}</h2><nav>'
        for target in TABS:
            anchor = sport if target=='Games' else sport+target
            active = ' aria-current="page"' if target==tab else ''
            yield f'<a href="#{anchor}"{active}>{target}</a>'
        yield '</nav>'
        if not part:
            yield '<p>Saved data unavailable.</p></article>'
            continue
        if part['limited']:
            yield '<p>Limited coverage · some saved records or sources are unavailable.</p>'
        if part['warning']=='calendar':
            yield '<p>Calendar coverage is unverified. The number of missing games is unknown.</p>'
        if part['warning']=='week2':
            yield '<p>2026 Week 2 uses the September 9 ELWAY release. The September 17 workbook failed time validation and is excluded.</p>'
        if part['total'] > len(part['rows']):
            yield f'<p>Showing the latest {len(part["rows"])} of {part["total"]} saved rows across this sport.</p>'
        if part['asof']:
            yield '<aside>Latest saved report or board · '+clock(part['asof'])+'</aside>'
        yield '<aside>'+{
            'NCAA':'Game-day status is at import. Advance forecasts are diagnostic. History uses saved game-day scoring only. UNK means team code unavailable.',
            'NFL':'Upcoming saved boards and latest season reports. Home values include the tie adjustment. Historical scores use payout-adjusted squared error.',
            'MLB':'Saved report opportunities. A game may have multiple observations. Regular season and postseason are separate.'
        }[sport]+'</aside>'
        if tab=='Performance':
            for group in (('Regular','Postseason') if sport=='MLB' else ('Report' if sport=='NFL' else 'History',)):
                subset = [g for g in history if g['kind']==group]
                paired = [g for g in subset if g['market_loss'] is not None and
                          (sport=='MLB' or g['model_loss'] is not None)]
                n = len(paired)
                yield f'<section><h2>{group} · {n} of {len(subset)} shown scored'
                yield ('</h2>' if sport=='MLB' else ' in pairs</h2>')
                if n:
                    for field,label in [('model_loss','ELWAY' if sport=='NFL' else 'COOPER'),('market_loss','Kalshi')]:
                        if field=='model_loss' and sport=='MLB':
                            continue
                        mean = sum(g[field] for g in paired)/n
                        yield f'<div>{label}<em>{mean:.4f}</em></div>'
                yield '</section>'
            yield '<aside>Mean saved squared error for the displayed history. Lower is better. Excludes missing scores.</aside>'
        else:
            rows = games if tab=='Games' else history
            yield '<p>Tap a matchup for saved values for the second team. A dash means unavailable.</p>'
            if not rows:
                yield '<p>No saved matchups in this view.</p>'
            yield '<div class="grid">'
            for kind in dict.fromkeys(g['kind'] for g in rows):
                batch = [g for g in rows if g['kind']==kind]
                yield f'<section><h2>{kind} · {len(batch)}</h2>'
                from itertools import groupby
                for day, daily in groupby(batch, key=lambda g:g['day']):
                    games_on_day = list(daily)
                    if len(batch)>12:
                        yield f'<details><summary>{day or "Undated"} · {len(games_on_day)} matchups</summary>'
                    for g in games_on_day:
                        yield card(g)
                    if len(batch)>12:
                        yield '</details>'
                yield '</section>'
            yield '</div>'
        yield '</article>'


def navigation(data, now):
    yield '<nav aria-label="Sports and operations">'
    for target in (*SPORTS,'Operations'):
        yield f'<a href="#{target}">{target}</a>'
    yield '</nav>'
    if data is not None:
        validate_games(data,now)
        age = now-data['built']
        if age >= 3600:
            data = None
        else:
            yield '<aside>Saved data checked '+clock(data['built'])+' · Central time</aside>'
            yield '<aside>Prices and forecasts are saved observations. Checking for updates does not refresh them.</aside>'
            if age >= 300:
                yield '<p>Stale games snapshot</p>'
    if data is None:
        yield '<p>Games snapshot unavailable. Operations is separate.</p>'
    for sport in SPORTS:
        yield from panels(sport,data and data[sport])
    yield '<article id="Operations"><h2>Operations</h2>'


def render(snapshot, now, games=None, *, expanded=False):
    data = validate(snapshot, now)
    age = now - data['checked']
    check(age < 3600 and now - data['published'] < 3600)
    stale = age >= 300 or now - data['published'] >= 300
    pieces = ['<!doctype html><html lang="en"><meta charset="utf-8">',
              '<meta name="viewport" content="width=device-width,initial-scale=1">',
              '<title>Pops’ Edge · Private reader</title><style>', STYLE, NAV_STYLE if expanded else '',
              '</style><main><header><small>POPS’ EDGE &nbsp; / &nbsp; PRIVATE</small>',
              '<h1>Pops’ Edge</h1>' if expanded else '<h1>Saved summary</h1>',
              '<strong>Stale snapshot</strong>' if stale else '',
              '<p>Operations checked ' + clock(data['checked']) + '</p>',
              '<p>Health published ' + clock(data['published']) + '</p></header>']
    if expanded:
        pieces.extend(navigation(games,now))
    rows = iter(data['rows'])
    for league, items in GROUPS:
        pieces.append('<section><h2>' + league + '</h2>')
        for _, label, minutes in items:
            state, received = next(rows)
            overdue = received is not None and (stale or now - received >= minutes * 60)
            when = clock(received) if received else 'No verified time'
            if overdue and state == 'Healthy':
                state = 'Stale'
            elif overdue:
                when += ' · Stale'
            pieces.append(f'<div><span>{label}<time>{when}</time></span>'
                          f'<b class="{state}">{state}</b></div>')
        pieces.append('</section>')
    pieces.append('<footer>Saved checks only. Times are Central. Reload to see a newer snapshot.'
                  ' Forecast checks cover the morning workflow.</footer>'
                  + ('</article>' if expanded else '') + '</main></html>')
    return ''.join(pieces).encode()


def handler(directory, drop, game_drop=None):
    game_drop = game_drop or drop
    class Viewer(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(4)
            super().setup()

        def log_message(self, *args):
            pass

        def send_error(self, code, *args):
            self.reply(403)

        def reply(self, status, body=b''):
            self.send_response_only(status)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'private, no-store, max-age=0')
            self.send_header('CDN-Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.send_header('Connection', 'close')
            self.close_connection = True
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            try:
                check(self.raw_requestline in (b'GET / HTTP/1.1\r\n', b'GET / HTTP/1.0\r\n'))
                check(not self.headers.defects)
                check(not any(k in self.headers for k in ('Upgrade', 'Transfer-Encoding',
                          'Content-Length', 'Expect', 'X-HTTP-Method-Override')))
                policy = load(directory / 'policy.json')
                check(re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', policy['host']))
                check(self.headers.get_all('Host') == [policy['host']])
                token, = self.headers.get_all('Cf-Access-Jwt-Assertion', [])
                authorize(token, policy, load(directory / 'keys.json'), time.time())
            except Exception:
                return self.reply(403)
            try:
                now = time.time()
                try:
                    games = validate_games(load(game_drop / 'games.json',MAX_BYTES),now)
                except Exception:
                    games = None
                body = render(load(drop / 'snapshot.json'), now, games, expanded=True)
            except Exception:
                return self.reply(503, b'Saved summary unavailable.')
            self.reply(200, body)
    return Viewer


if __name__ == '__main__':
    from pathlib import Path
    import sys
    HTTPServer(('127.0.0.1', 8776), handler(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))).serve_forever()
