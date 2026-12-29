"""Optional authenticated compact parses. Never evidence or validation authority."""
from collections import Counter
from pathlib import Path
import fcntl
import hashlib
import hmac
import json
import math
import types
import os
import secrets
import stat
import sys
import uuid

SCHEMA = 'nfl-compact-schedule-cache-v1'
MAX_ENTRY = 256 * 1024
MAX_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 4096


def code_identity(value):
    # Avoid marshal's process-dependent intern/reference representation.
    if isinstance(value, types.CodeType):
        return ['code', value.co_code.hex(), value.co_names, value.co_varnames,
                value.co_argcount, value.co_kwonlyargcount, value.co_flags,
                [code_identity(v) for v in value.co_consts]]
    if type(value) is bytes:
        return ['bytes', value.hex()]
    if type(value) in (tuple, frozenset):
        values = [code_identity(v) for v in value]
        return [type(value).__name__, sorted(values, key=repr) if type(value) is frozenset else values]
    if value is Ellipsis:
        return ['ellipsis']
    return [type(value).__name__, value]


def recursion_context():
    # Match the parse call's available Python recursion budget. This is not a
    # validity decision: different budgets miss and execute the original parser.
    if sys.gettrace() is not None or sys.getprofile() is not None:
        raise ValueError('Instrumented parser context uses normal parsing')
    depth = 0
    frame = sys._getframe(1)
    while frame is not None:
        depth += 1
        frame = frame.f_back
    return [sys.getrecursionlimit(), depth, sys.get_int_max_str_digits()]


def fingerprint():
    # Conservative: invalidate on any dependency-file or interpreter change.
    import nfl_schedule, nfl_performance_sources, retrieve_kalshi_nfl, nfl_forecast_import
    import datetime, json.decoder, json.scanner
    modules = (nfl_schedule, nfl_performance_sources, retrieve_kalshi_nfl,
               nfl_forecast_import, datetime, json, json.decoder, json.scanner, uuid)
    files = [(m.__name__, hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()) for m in modules]
    files.append(('codec', hashlib.sha256(Path(__file__).read_bytes()).hexdigest()))
    loaded = [hashlib.sha256(encode(code_identity(fn.__code__))).hexdigest() for fn in
              (nfl_schedule.parse_details, nfl_schedule.scope, nfl_performance_sources.schedule_inputs, retrieve_kalshi_nfl.aware)]
    identity = [SCHEMA, sys.version, sys.implementation.cache_tag, sys.byteorder, files, loaded]
    return hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('Duplicate cache field')
        result[key] = value
    return result


def constant(_):
    raise ValueError('Non-finite cache number')


def supported(value):
    # Cache bound only: unsupported results still use the ordinary parser.
    pending = [(value, 0)]
    nodes = 0
    while pending:
        item, depth = pending.pop()
        nodes += 1
        if depth > 64 or nodes > 20000:
            return False
        kind = type(item)
        if kind is dict:
            if any(type(k) is not str for k in item):
                return False
            pending.extend((v, depth + 1) for v in item.values())
        elif kind is list:
            pending.extend((v, depth + 1) for v in item)
        elif kind is float:
            if not math.isfinite(item):
                return False
        elif kind not in (str, int, bool, type(None)):
            return False
    return True


def unpack(value, season, week):
    import nfl_schedule as schedule
    if not supported(value) or type(value) is not list or len(value) != 2:
        raise ValueError('Invalid compact parse')
    rows, games = value
    if type(rows) is not list or type(games) is not list or not 1 <= len(rows) == len(games) <= 16:
        raise ValueError('Invalid compact population')
    ids = set()
    fields = {'game_id', 'season', 'week', 'home', 'away', 'neutral', 'kickoff', 'status', 'venue'}
    for row in rows:
        if type(row) is not dict or set(row) != fields:
            raise ValueError('Invalid compact row')
        gid = str(uuid.UUID(row['game_id']))
        if gid != row['game_id'] or gid in ids or type(row['season']) is not int or type(row['week']) is not int or (row['season'], row['week']) != (season, week):
            raise ValueError('Invalid compact scope')
        if row['home'] not in schedule.NAMES or row['away'] not in schedule.NAMES or row['home'] == row['away'] or type(row['neutral']) is not bool or type(row['status']) is not str:
            raise ValueError('Invalid compact identity')
        if row['kickoff'] is not None:
            schedule.aware(row['kickoff'])
        ids.add(gid)
    game_ids = set()
    for game in games:
        if type(game) is not dict or not {'id', 'status', 'homeTeam', 'awayTeam'} <= set(game) <= {'id', 'status', 'homeTeam', 'awayTeam', 'summary'}:
            raise ValueError('Invalid compact game')
        gid = str(uuid.UUID(game['id']))
        if gid in game_ids or type(game['status']) is not str or any(type(game[s]) is not dict or set(game[s]) - {'id'} for s in ('homeTeam', 'awayTeam')):
            raise ValueError('Invalid compact team')
        game_ids.add(gid)
    if game_ids != ids:
        raise ValueError('Invalid compact binding')
    return rows, games


class ScheduleParseCache:
    """Explicit opt-in for writers and readers. Default engines do not construct this."""
    def __init__(self, data):
        self.stats = Counter()
        self.entries = self.control = None
        self.key = self.identity = None
        self.count = self.bytes = 0
        self.writable = False
        try:
            self.identity = fingerprint()
            data = Path(data).absolute()
            if data.is_symlink():
                raise ValueError('Symlinked cache root')
            data = data.resolve(strict=True)
            root = os.open(data, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                if os.fstat(root).st_uid != os.getuid():
                    raise ValueError('Foreign cache root')
                derived = self.directory(root, 'derived-cache')
                try:
                    version = self.directory(derived, 'schedule-parses-v1')
                    try:
                        self.entries = self.directory(version, 'entries')
                    finally:
                        os.close(version)
                finally:
                    os.close(derived)
                self.control = self.directory(root, 'cache-control')
            finally:
                os.close(root)
            # Only one engine can admit entries against its capacity scan.
            # Contending engines can still verify existing entries.
            try:
                fcntl.flock(self.entries, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self.writable = False
            else:
                self.scan()
            try:
                self.key = self.read(self.control, 'schedule-parses-v1.key', 32, 0o600)
            except FileNotFoundError:
                if not self.writable or self.count:
                    raise ValueError('Missing established cache key')
                fd = os.open('schedule-parses-v1.key', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.control)
                try:
                    with os.fdopen(fd, 'wb') as stream:
                        stream.write(secrets.token_bytes(32))
                except BaseException:
                    # A failed partial key is never replaced automatically.
                    raise
                self.key = self.read(self.control, 'schedule-parses-v1.key', 32, 0o600)
            if len(self.key) != 32:
                raise ValueError('Invalid cache key')
        except (OSError, ValueError, TypeError, RuntimeError, AttributeError, ImportError):
            self.stats['disabled'] += 1
            self.key = None
            self.writable = False

    @staticmethod
    def directory(parent, name):
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            os.close(fd)
            raise ValueError('Insecure cache directory')
        return fd

    @staticmethod
    def read(parent, name, limit, mode=0o600):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) != mode or before.st_size > limit:
                raise ValueError('Invalid cache file')
            raw = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
            named = os.stat(name, dir_fd=parent, follow_symlinks=False)
            attrs = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            if len(raw) > limit or attrs(before) != attrs(after) or attrs(after) != attrs(named):
                raise ValueError('Cache file changed')
            return raw

    def scan(self):
        self.count = self.bytes = 0
        with os.scandir(self.entries) as entries:
            for entry in entries:
                self.count += 1
                if self.count > MAX_ENTRIES:
                    self.writable = False
                    return
                info = entry.stat(follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    self.writable = False
                    return
                self.bytes += info.st_size
                if self.bytes > MAX_BYTES:
                    self.writable = False
                    return
        self.writable = True

    def binding(self, digest, season, week, context):
        import nfl_schedule
        nfl_schedule.scope(season, week)
        if type(digest) is not str or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise ValueError('Invalid cache digest')
        if (type(context) is not list or len(context) != 3
                or any(type(n) is not int for n in context)
                or context[0] <= 0 or context[1] <= 0 or context[2] < 0):
            raise ValueError('Missing parser recursion context')
        return [SCHEMA, self.identity, digest, season, week, context]

    def name(self, binding):
        return hashlib.sha256(encode(binding)).hexdigest() + '.json'

    def current_key(self):
        if self.key is None:
            return False
        try:
            value = self.read(self.control, 'schedule-parses-v1.key', 32, 0o600)
            if not hmac.compare_digest(value, self.key):
                raise ValueError('Cache key changed')
            return True
        except (OSError, ValueError):
            self.key = None
            self.writable = False
            self.stats['disabled'] += 1
            return False

    def get(self, digest, season, week, *, context=None):
        if not self.current_key():
            return None
        try:
            binding = self.binding(digest, season, week, context)
            raw = self.read(self.entries, self.name(binding), MAX_ENTRY)
            tag, payload = raw.split(b'\n', 1)
            expected = hmac.digest(self.key, payload, 'sha256').hex().encode()
            if len(tag) != 64 or not hmac.compare_digest(tag, expected):
                raise ValueError('Cache authentication failed')
            value = json.loads(payload, object_pairs_hook=pairs, parse_constant=constant)
            if type(value) is not dict or set(value) != {'binding', 'value'} or value['binding'] != binding:
                raise ValueError('Cache binding differs')
            result = unpack(value['value'], season, week)
            self.stats['hit'] += 1
            return result
        except FileNotFoundError:
            self.stats['miss'] += 1
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, OverflowError, AttributeError):
            self.stats['rejected'] += 1
        return None

    def put(self, digest, season, week, value, *, context=None):
        if not self.current_key() or not self.writable:
            return
        temporary = None
        try:
            # Only compact successful ordinary parser output may be serialized.
            if type(value) is not tuple or len(value) != 2:
                return
            binding = self.binding(digest, season, week, context)
            payload = encode({'binding': binding, 'value': list(value)})
            if len(payload) + 65 > MAX_ENTRY:
                self.stats['oversized'] += 1
                return
            restored = unpack(json.loads(payload, object_pairs_hook=pairs, parse_constant=constant)['value'], season, week)
            if encode(list(restored)) != encode(list(value)):
                return
            raw = hmac.digest(self.key, payload, 'sha256').hex().encode() + b'\n' + payload
            if self.count + 2 > MAX_ENTRIES or self.bytes + 2 * len(raw) > MAX_BYTES:
                self.stats['capacity'] += 1
                return
            temporary = '.tmp-' + secrets.token_hex(16)
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.entries)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
            try:
                os.link(temporary, self.name(binding), src_dir_fd=self.entries, dst_dir_fd=self.entries, follow_symlinks=False)
            except FileExistsError:
                self.stats['existing'] += 1
            else:
                self.count += 1
                self.bytes += len(raw)
                self.stats['write'] += 1
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, OverflowError, AttributeError):
            self.stats['write_failure'] += 1
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary, dir_fd=self.entries)
                except OSError:
                    self.writable = False
                    self.stats['write_failure'] += 1

    def parse(self, raw, season, week):
        import nfl_performance_sources as sources
        try:
            context = recursion_context()
        except (AttributeError, RuntimeError, ValueError):
            self.stats['disabled'] += 1
            return sources.schedule_inputs(raw, season, week)
        digest = hashlib.sha256(raw).hexdigest()
        result = self.get(digest, season, week, context=context)
        if result is None:
            result = sources.schedule_inputs(raw, season, week)
            self.put(digest, season, week, result, context=context)
        return result

    def close(self):
        for name in ('entries', 'control'):
            fd = getattr(self, name, None)
            if fd is not None:
                os.close(fd)
                setattr(self, name, None)
        self.key = None

    def __del__(self):
        self.close()


def optional_cache(data, evidence):
    if data is not None:
        try:
            if not Path(data).resolve().is_relative_to(Path(evidence).resolve()):
                return ScheduleParseCache(data)
        except (OSError, ValueError, RuntimeError):
            pass
    return None
