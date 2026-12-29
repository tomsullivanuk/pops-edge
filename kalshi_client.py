"""Local arbitration for public market reads. No response cache or research data."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from email.utils import parsedate_to_datetime
from pathlib import Path
import hashlib
import http.client
import sqlite3
import time
import uuid
from urllib.parse import urlsplit
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = Path.home() / "Library/Application Support/PopsEdge/Kalshi"
BASE = "https://external-api.kalshi.com/trade-api/v2"
GAP = .15  # local budget for starts across processes
_context = ContextVar("kalshi_read", default=(None, None, 0, False))


@contextmanager
def observation(run=None, deadline=None, attempt=0, urgent=False):
    token = _context.set((run, deadline, attempt, urgent))
    try:
        yield
    finally:
        _context.reset(token)


@contextmanager
def capture_scope(run):
    # Preserve an outer acquisition deadline, priority and retry identity.
    _, deadline, attempt, urgent = _context.get()
    with observation(run, deadline, attempt, urgent):
        yield


class LocalHold(OSError):
    """No provider request was sent."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _read(url, timeout, limit, sport):
    if sport == "NFL":
        # Retain the original NFL public transport and its default verified TLS.
        import requests
        with requests.Session() as session:
            session.trust_env = False
            with session.get(url, headers={"Accept": "application/json"}, timeout=timeout,
                             allow_redirects=False, stream=True) as response:
                body = bytearray()
                for piece in response.iter_content(65536):
                    body.extend(piece)
                    if len(body) > limit:
                        break
                return response.status_code, bytes(body[:limit+1]), dict(response.headers)
    opener = build_opener(ProxyHandler({}), NoRedirect())
    request = Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        response = opener.open(request, timeout=timeout)
    except HTTPError as exc:
        response = exc
    with response:
        return response.code, response.read(limit + 1), dict(response.headers)


def retryable(status):
    """The caller must record each permitted retry separately."""
    return status in (None, 408, 500, 502, 503, 504)


def _delay(code, headers):
    if code not in (429, 503):
        return 0
    value = next((str(v) for k, v in headers.items() if k.lower() == "retry-after"), "")
    try:
        seconds = int(value) if value.isdecimal() else parsedate_to_datetime(value).timestamp() - time.time()
    except (TypeError, ValueError, OverflowError, OSError):
        seconds = 0
    return min(86400, max(30 if code == 429 else 0, seconds))


@contextmanager
def _write(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield


def _prepare(db):
    db.execute("CREATE TABLE IF NOT EXISTS gate(id INTEGER PRIMARY KEY, next REAL, hold REAL, clean REAL)")
    db.execute("INSERT OR IGNORE INTO gate VALUES(1,0,0,0)")
    db.execute("""CREATE TABLE IF NOT EXISTS calls(
        id TEXT PRIMARY KEY, sport TEXT, kind TEXT, fingerprint TEXT, scope TEXT,
        priority INTEGER, queued REAL, expires REAL, sent REAL, ended REAL,
        status INTEGER, outcome TEXT, retry INTEGER)""")
    db.execute("CREATE INDEX IF NOT EXISTS pending ON calls(outcome, priority, queued)")
    db.execute("CREATE INDEX IF NOT EXISTS by_scope ON calls(scope) WHERE scope IS NOT NULL")
    db.execute("CREATE INDEX IF NOT EXISTS by_time ON calls(queued)")


def _admit(db, key, scope, budget, deadline):
    while True:
        with _write(db):
            now = time.time()
            due, hold, clean = db.execute("SELECT next,hold,clean FROM gate WHERE id=1").fetchone()
            if now >= clean:
                db.execute("DELETE FROM calls WHERE queued < ?", (now - 30*86400,))
                db.execute("UPDATE gate SET clean=? WHERE id=1", (now + 86400,))
            if budget <= time.monotonic() or (deadline and now >= deadline):
                raise LocalHold("deadline")
            if hold > now:
                raise LocalHold("cooldown")
            if scope and db.execute("SELECT 1 FROM calls WHERE scope=? AND sent IS NOT NULL LIMIT 1", (scope,)).fetchone():
                raise LocalHold("duplicate")
            first = db.execute("""SELECT id FROM calls WHERE outcome='waiting' AND expires>?
                                   ORDER BY priority,queued,id LIMIT 1""", (now,)).fetchone()
            if first == (key,) and due <= now:
                db.execute("UPDATE gate SET next=? WHERE id=1", (now + GAP,))
                db.execute("UPDATE calls SET sent=?,outcome='started' WHERE id=?", (now,key))
                return
        time.sleep(min(.04, max(.005, due-now)))


def get(sport, url, *, timeout, limit, urgent=False):
    """One authorized GET per attempt. Sport adapters retain retry and receipt ownership."""
    if not 0 < timeout <= 60 or not 0 < limit <= 8*1024*1024:
        raise ValueError("Invalid request bounds")
    parsed = urlsplit(url)
    if (sport not in ('NFL','NCAA','MLB') or parsed.scheme != 'https'
            or parsed.netloc not in ('external-api.kalshi.com','api.elections.kalshi.com')
            or not parsed.path.startswith('/trade-api/v2/') or parsed.fragment
            or '..' in parsed.path or '%' in parsed.path or '\\' in parsed.path):
        raise ValueError("Invalid public market URL")
    path = parsed.path[len('/trade-api/v2/'):]
    if not path.startswith(('series/', 'events/', 'markets/', 'historical/markets/')) and path not in ('markets','historical/cutoff'):
        raise ValueError("Unsupported read")
    kind = 'book' if path.endswith('/orderbook') else 'catalog' if path == 'markets' else 'metadata'
    run, deadline, attempt, near = _context.get()
    now = time.time()
    priority = 0 if near or urgent or (deadline and deadline-now <= 1800) else 1 if deadline else 2
    fingerprint = hashlib.sha256(url.encode()).hexdigest()
    scope = None if not run else hashlib.sha256(repr((sport,run,attempt,fingerprint)).encode()).hexdigest()
    key = uuid.uuid4().hex
    budget = time.monotonic() + timeout
    try:
        ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise LocalHold("storage") from exc
    started = False
    status, outcome, delay = None, 'transport_error', 0
    try:
        with closing(sqlite3.connect(ROOT/'requests.sqlite', timeout=min(timeout,.5), isolation_level=None)) as db:
            _prepare(db)
            db.execute("INSERT INTO calls VALUES(?,?,?,?,?,?,?,?,NULL,NULL,NULL,'waiting',?)",
                       (key,sport,kind,fingerprint,scope,priority,now,now+timeout,attempt))
            try:
                _admit(db,key,scope,budget,deadline)
                remaining = budget - time.monotonic()
                if remaining <= 0 or (deadline and time.time() >= deadline):
                    raise LocalHold("deadline")
                started = True
                status, raw, headers = _read(url,remaining,limit,sport)
                delay = _delay(status,headers)
                outcome = 'oversize' if len(raw)>limit else 'ok' if status==200 else 'http_error'
                return status,raw,headers
            except LocalHold as exc:
                outcome = str(exc)
                raise
            except http.client.HTTPException as exc:
                raise OSError("Kalshi response error") from exc
            finally:
                with _write(db):
                    if delay:
                        db.execute("UPDATE gate SET hold=max(hold,?) WHERE id=1",(time.time()+delay,))
                    db.execute("UPDATE calls SET ended=?,status=?,outcome=? WHERE id=?",
                               (time.time(),status,outcome,key))
    except sqlite3.Error as exc:
        if started:
            raise OSError("Kalshi request log unavailable after dispatch") from exc
        raise LocalHold("storage") from exc
