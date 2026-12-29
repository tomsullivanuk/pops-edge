"""Disposable, content-checked NFL reader snapshot. Never an evidence store."""
from contextlib import nullcontext
from copy import deepcopy
import hashlib
import os
import shutil
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock

import nfl_forecast_import as base
from nfl_performance import Performance, RULE_FILE, PARTIAL_RULE_FILE, GAME_RULE_FILE, instant
from nfl_performance_sources import LEGACY_OUTCOME_RULE
from nfl_forecast_time import RULE_FILE as FILE_TIME_RULE_FILE


class Replay(Performance):
    """Memoize only inside a private immutable snapshot, including legacy replay."""
    # This private snapshot already memoizes decoded events. Rewalking them to
    # budget a second form of sharing costs more than the legacy projection.
    PAIR_SNAPSHOT_BYTES = 0

    def __init__(self, root):
        self.memo = {}
        super().__init__(root)

    def remembered(self, key, fn):
        if key not in self.memo:
            self.memo[key] = fn()
        return deepcopy(self.memo[key])

    def events(self):
        return self.remembered('events', lambda: super(Replay, self).events())

    def validate_starting_cohort(self):
        return self.remembered('cohort', lambda: super(Replay, self).validate_starting_cohort())

    def decode(self, event, **kwargs):
        kwargs.setdefault('outcome_rule', LEGACY_OUTCOME_RULE)
        key = ('decode', base.encode(event), base.encode(kwargs))
        return self.remembered(key, lambda: super(Replay, self).decode(event, **kwargs))

    def parsed(self, function, *args, **kwargs):
        parts=[hashlib.sha256(a).hexdigest() if isinstance(a,bytes) else a for a in args]
        key=('parsed',function.__module__,function.__name__,base.encode(parts),base.encode(kwargs))
        return self.remembered(key, lambda:function(*args,**kwargs))


class ReaderCache:
    # One snapshot per reader, not an unbounded collection of historical versions.
    MAX_BYTES = 2 * 1024 * 1024 * 1024
    CHUNK_BYTES = 1024 * 1024
    FREE_RESERVE = 512 * 1024 * 1024

    def __init__(self, root, *, schedule_cache_data=None):
        self.root = Path(root)
        self.schedule_cache_data = schedule_cache_data
        self.lock = RLock()
        self.identity = None
        self.temporary = None
        self.engine = None
        self.reports = {}

    @staticmethod
    def _signature(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def _stream(self, path, destination, remaining):
        """Hash the same chunks we copy. A growing file cannot bypass the limit."""
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), 'rb') as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise ValueError('Saved reader requires regular files')
            if before.st_size > remaining:
                raise ValueError('Saved reader snapshot exceeds 2 GiB disk capacity; inspect capacity')
            if destination is not None:
                destination.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            size = 0
            with (destination.open('xb') if destination is not None else nullcontext()) as output:
                while chunk := source.read(self.CHUNK_BYTES):
                    size += len(chunk)
                    if size > remaining:
                        raise ValueError('Saved reader snapshot exceeds 2 GiB disk capacity; inspect capacity')
                    digest.update(chunk)
                    if output is not None:
                        output.write(chunk)
            after = os.fstat(source.fileno())
            if (size != before.st_size or self._signature(before) != self._signature(after)
                    or self._signature(after) != self._signature(path.lstat())):
                raise ValueError('Saved NFL data changed while reading; reopen the page')
            return size, digest.hexdigest()

    def scan(self, destination=None):
        """Keep only file identities and sizes in memory, never the archive."""
        if self.root.is_symlink():
            raise ValueError('Aliased performance evidence is not allowed')
        digest = hashlib.sha256()
        files = {}
        total = 0

        def fail(error):
            raise error

        paths = []
        if self.root.exists():
            for folder, dirs, names in os.walk(self.root, onerror=fail):
                if any((Path(folder)/d).is_symlink() for d in dirs):
                    raise ValueError('Aliased performance evidence is not allowed')
                paths.extend(Path(folder)/name for name in names)
        for path in sorted(paths):
            if path.is_symlink():
                raise ValueError('Aliased performance evidence is not allowed')
            name = str(path.relative_to(self.root))
            if name == '.lock':
                continue
            target = destination/name if destination is not None else None
            size, checksum = self._stream(path, target, self.MAX_BYTES - total)
            digest.update(base.encode([name, checksum]))
            files[name] = size
            total += size
        for path in (RULE_FILE, PARTIAL_RULE_FILE, GAME_RULE_FILE, FILE_TIME_RULE_FILE):
            digest.update(path.read_bytes())
        return digest.hexdigest(), files

    def prepare(self):
        identity, inventory = self.scan()
        if identity != self.identity:
            self.clear()
            temporary = TemporaryDirectory(prefix='pops-nfl-reader-')
            try:
                root = Path(temporary.name)
                if shutil.disk_usage(root).free < sum(inventory.values()) + self.FREE_RESERVE:
                    raise ValueError('Insufficient temporary disk space for saved NFL snapshot')
                captured, files = self.scan(destination=root)
                if identity != captured or identity != self.scan()[0]:
                    raise ValueError('Saved NFL data changed while reading; reopen the page')
                self.engine = Replay(root) if 'activation.json' in files else None
                if self.engine and self.schedule_cache_data is not None:
                    from nfl_schedule_parse_cache import optional_cache
                    self.engine.schedule_cache = optional_cache(self.schedule_cache_data, self.root)
                self.temporary = temporary
                self.identity = identity
            except Exception:
                temporary.cleanup()
                self.clear()
                raise
        return self.engine

    def verify(self):
        if self.scan()[0] != self.identity:
            self.clear()
            raise ValueError('Saved NFL data changed while reading; reopen the page')

    def clear(self):
        self.identity = None
        self.engine = None
        self.reports = {}
        if self.temporary:
            self.temporary.cleanup()
            self.temporary = None

    def __del__(self):
        if self.temporary:
            self.temporary.cleanup()

    def report(self, report):
        identity = report['report_id']
        if self.engine is None:
            raise ValueError('Weekly performance is not initialized')
        if instant(report['boundary']) > instant(self.engine.clock()):
            raise ValueError('Analysis boundary is in the future')
        if identity not in self.reports:
            self.reports[identity] = self.engine.replay_report(self.engine.root/'reports'/(identity+'.json'))
        return deepcopy(self.reports[identity])
