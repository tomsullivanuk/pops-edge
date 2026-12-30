"""Build new, paused reader state from a frozen private snapshot only."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import stat


# Never install monitor state as an active sender. Keep historical records
# separately for reconciliation. The existing agents remain their sole owners.
HISTORY = ('phone-alerts/state.json', 'heartbeat/state.json',
           'operations-health/status.json', 'COOPER/health/alert-state.json',
           'recovery-3a/watch.json', 'recovery-3a/enabled')
JOURNAL = 'recovery-3a/events.sqlite'
BASELINE = 'elway-watch/baseline.json'


def _check(condition):
    if not condition:
        raise ValueError('Invalid or incomplete frozen reader state')


def _regular(root, name):
    path = root/name
    _check(path.resolve(strict=True) == path)
    info = path.stat()
    _check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return path.read_bytes()


def _snapshot(root):
    claims = []
    for path in (root/'elway-watch').iterdir():
        if path.name == 'baseline.json':
            continue
        _check(path.name == 'events.log' or re.fullmatch('[0-9a-f]{64}\\.json', path.name))
        claims.append('elway-watch/' + path.name)
    # Require a closed SQLite snapshot, never guess at WAL or rollback state.
    _check(not list((root/'recovery-3a').glob('events.sqlite-*')))
    data = {name: _regular(root, name) for name in (*HISTORY, JOURNAL, BASELINE, *claims)}
    _check(data['recovery-3a/enabled'] in (b'0', b'1'))
    base = json.loads(data[BASELINE])
    _check(type(base['baseline']) is int and isinstance(base['known'], list)
           and all(re.fullmatch('[0-9a-f]{64}', key) for key in base['known']))
    for name in claims:
        if name.endswith('.json'):
            _check(isinstance(json.loads(data[name]), dict))
    for name in HISTORY:
        if name.endswith('.json'):
            _check(isinstance(json.loads(data[name]), dict))
    phone = json.loads(data['phone-alerts/state.json'])
    _check(phone.get('version') == 1 and isinstance(phone.get('events'), dict)
           and isinstance(phone.get('history'), list))
    return data


def _journal(path):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        _check(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)])
        db.execute('SELECT action, at FROM sent LIMIT 1')
        _check(not db.execute("SELECT id FROM log WHERE result='Running'").fetchone())


def stage_paused(snapshot, destination):
    """Use a new private directory. Only a returned receipt authorizes inspection.

    Both paths must be absolute and free of aliases. If a copy fails, retain
    the incomplete directory for diagnosis and never reuse it.
    """
    source, target = Path(snapshot), Path(destination)
    _check(source.resolve(strict=True) == source and target.parent.resolve(strict=True) == target.parent)
    _check(not source.is_relative_to(target) and not target.is_relative_to(source))
    data = _snapshot(source)
    _journal(source/JOURNAL)
    target.mkdir(mode=0o700)
    hashes = {}
    for name, raw in data.items():
        out = target/'preserved'/name if name in HISTORY else target/name
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with out.open('xb') as f:
            f.write(raw)
        _check(_regular(target, out.relative_to(target)) == raw)
        hashes[name] = hashlib.sha256(raw).hexdigest()
    _journal(target/JOURNAL)
    _check(data == _snapshot(source))
    with (target/'recovery-3a/enabled').open('xb') as f:
        f.write(b'0')
    receipt = dict(version=1, recovery='paused', source_sha256=hashes)
    with (target/'transfer.json').open('x') as f:
        json.dump(receipt, f, sort_keys=True)
    return receipt
