"""Offline projection. The sandbox allows one fixed input and a private output."""
import json
import os
import tempfile
import time
from pathlib import Path

from phone_schema import FIELDS, STATES, load, stamp, validate


def project(source, now):
    checked = stamp(source['checked'], now)
    rows = []
    for name, _, _ in FIELDS:
        try:
            state, _, received = source['rows'][name]
            rows.append([state if state in STATES else 'Unavailable',
                         stamp(received, source['checked'])])
        except (ValueError, TypeError, KeyError, OverflowError):
            rows.append(['Unavailable', None])
    return validate(dict(version='phone-1', published=int(now), checked=checked, rows=rows), now)


def publish(source, directory):
    if directory.resolve() != directory or directory.stat().st_mode & 0o077:
        raise ValueError('Private directory required')
    data = project(load(source, 8_000_000), time.time())
    with tempfile.NamedTemporaryFile(mode='w', dir=directory, delete=False) as f:
        json.dump(data, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, directory / 'snapshot.json')


if __name__ == '__main__':
    import sys
    os.umask(0o077)
    publish(Path(sys.argv[1]), Path(sys.argv[2]))
