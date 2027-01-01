"""Fetch only public signing keys. The isolated origin has no outbound access."""
import http.client
import json
import os
from pathlib import Path
import re
import tempfile
import time

from phone_schema import check, load


def update(directory):
    issuer = load(directory / 'policy.json')['issuer']
    check(re.fullmatch(r'https://[a-z0-9-]+\.cloudflareaccess\.com', issuer))
    conn = http.client.HTTPSConnection(issuer.removeprefix('https://'), timeout=10)
    try:
        conn.request('GET', '/cdn-cgi/access/certs')
        response = conn.getresponse()
        check(response.status == 200)
        raw = response.read(65537)
        check(len(raw) <= 65536)
        keys = json.loads(raw)['keys']
        check(0 < len(keys) <= 20)
        selected = [{name: k[name] for name in ('kid', 'kty', 'n', 'e')} for k in keys
                    if k.get('use', 'sig') == 'sig' and k.get('alg', 'RS256') == 'RS256'
                    and k['kty'] == 'RSA']
        check(selected and len(selected) == len({k['kid'] for k in selected}))
    finally:
        conn.close()
    with tempfile.NamedTemporaryFile(mode='w', dir=directory, delete=False) as f:
        json.dump(dict(issuer=issuer, updated=int(time.time()), keys=selected), f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, directory / 'keys.json')


if __name__ == '__main__':
    import sys
    os.umask(0o077)
    update(Path(sys.argv[1]))
