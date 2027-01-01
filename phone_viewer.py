"""Loopback phone origin. No reader, network client, provider or action endpoints."""
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import re
import time
from zoneinfo import ZoneInfo

from phone_schema import GROUPS, check, load, stamp, validate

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
    check(0 < claims['exp'] - claims['iat'] <= 3600 and claims['iat'] <= now < claims['exp'])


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


def render(snapshot, now):
    data = validate(snapshot, now)
    age = now - data['checked']
    check(age < 3600 and now - data['published'] < 3600)
    stale = age >= 300 or now - data['published'] >= 300
    pieces = ['<!doctype html><html lang="en"><meta charset="utf-8">',
              '<meta name="viewport" content="width=device-width,initial-scale=1">',
              '<title>Pops’ Edge · Private summary</title><style>', STYLE,
              '</style><main><header><small>POPS’ EDGE &nbsp; / &nbsp; PRIVATE</small>',
              '<h1>Saved summary</h1>',
              '<strong>Stale snapshot</strong>' if stale else '',
              '<p>Checked ' + clock(data['checked']) + '</p>',
              '<p>Published ' + clock(data['published']) + '</p></header>']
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
                  ' Forecast checks cover the morning workflow.</footer></main></html>')
    return ''.join(pieces).encode()


def handler(directory, drop):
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
                body = render(load(drop / 'snapshot.json'), time.time())
            except Exception:
                return self.reply(503, b'Saved summary unavailable.')
            self.reply(200, body)
    return Viewer


if __name__ == '__main__':
    from pathlib import Path
    import sys
    HTTPServer(('127.0.0.1', 8776), handler(Path(sys.argv[1]), Path(sys.argv[2]))).serve_forever()
