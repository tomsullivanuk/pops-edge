"""Season gates for explicit offline jobs. No scheduler or provider bindings."""
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo

import heartbeat
import phone_alerts
import ncaa_collect
import ncaa_maintenance

CT = ZoneInfo("America/Chicago")
START = datetime.fromisoformat("2026-12-22T22:00:00+00:00")
END = datetime.fromisoformat("2027-04-06T05:00:00+00:00")
REGISTRY_START = datetime(2026, 12, 25, tzinfo=CT)


def ncaa_tick(archive, registry_bytes, *, clock, recovery, transport, pause):
    def allowed():
        ncaa_collect.require(START <= clock() < END, "outside collection interval")

    def bounded(url):
        allowed()
        return transport(url)

    allowed()
    if archive.resolve().is_relative_to(Path(__file__).resolve().parent):
        raise ValueError("Use a separate archive")
    archive.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (archive/".lock").open("a") as lock:
        recovery.acquire(lock, "NCAA writer", END.timestamp())
        allowed()
        folder, result = ncaa_collect.collect(archive, bounded, registry_bytes=registry_bytes,
                                             clock=clock, pause=pause, recovery=recovery)
    issues = bool(result["issues"] or any(result["counts"].get(key)
                  for key in ("unmatched", "ambiguous", "inactive", "source_incomplete")))
    return folder, result, issues


def registry_check(root, now):
    """Publish only the inspection summary in an isolated copy. Never install mappings."""
    if now >= END:
        return
    ncaa_maintenance.require(now >= REGISTRY_START, "Outside season")
    with (root/"archive/.lock").open("r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = ncaa_maintenance.inspect(root, now)
        directory = root/"maintenance"
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("Invalid maintenance directory")
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
            f.write(json.dumps(result).encode())
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, directory/"latest.json")
        return result

def phone_tick(support, state, *, clock, send):
    """The caller provides private state and a sender. No pairing or native binding."""
    path = state/'state.json'
    with (state/'agent.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        current = phone_alerts.read(path) if path.exists() else phone_alerts.fresh()
        now = clock()
        phone_alerts.require(current['version'] == 1 and now >= current['checked'])
        phone_alerts.observe(current, support, now)
        phone_alerts.deliver(current, now, send, lambda s: heartbeat.save(s, path))
        heartbeat.save(current, path)


def heartbeat_tick(support, state, *, clock, send):
    path = state/'state.json'
    with (state/'pulse.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        heartbeat.tick(heartbeat.load(path), support, clock(), send, lambda s: heartbeat.save(s, path))


def shadow_tick(now, action, *, travel=False):
    # The installed shell guard must match the selected window at cutover.
    if now.timestamp() < (phone_alerts.TRAVEL_STOP if travel else phone_alerts.STOP):
        return action()
