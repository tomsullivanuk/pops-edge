"""Explicit, single-step Operations bindings for an isolated saved reader."""
from html import escape
from threading import Event, Lock
import fcntl

from edge_ops import Dashboard
from pe_recovery import Recovery
from performance_reader import safe_path


def writer_busy(recovery):
    """Check external writer admission without holding it for a long render."""
    try:
        with recovery.writer.open('rb') as handle:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False  # new private store, no writer yet
    except BlockingIOError:
        return True
    return False


class Preload:
    """Coalesce pending requests. Leave a request made during a read pending."""

    def __init__(self, workflow, recovery, read):
        self.workflow = workflow
        self.recovery = recovery
        self.read = read
        self.pending = None
        self.status = 'Waiting for startup'
        self.ready = Event()
        self._gate = Lock()
        self._worker = Lock()

    def request(self, reason):
        with self._gate:
            self.pending = reason
            self.ready.set()

    def _validated_read(self):
        body = self.read()
        if not isinstance(body, bytes) or b'saved games shown.' not in body:
            raise ValueError('No validated season page')

    def step(self):
        if not self._worker.acquire(False):
            return False
        try:
            with self._gate:
                if not self.pending:
                    self.ready.clear()
                    return False
                try:
                    busy = writer_busy(self.recovery)
                except OSError as exc:
                    self.status = f'Writer check failed ({type(exc).__name__})'
                    return False
                if busy or self.workflow.lock.locked() or self.workflow._writer_handle is not None:
                    self.status = 'Waiting for the NFL update to finish'
                    return False
                reason, self.pending = self.pending, None
                self.ready.clear()
            self.status = 'Preparing saved reports · ' + reason
            try:
                self.recovery.warm(self._validated_read)
            except Exception as exc:
                self.status = f'Could not preload ({type(exc).__name__}) · open NFL Performance to check'
                return False
            self.status = 'Completed · ' + reason
            return True
        finally:
            self._worker.release()


class Operations:
    """Private operator state only. No scheduler, automatic imports or transport."""

    def __init__(self, config, workflow, reader):
        self.state = state = config.state
        self.workbook_status = self.snapshot_status = None
        self.has_ncaa = config.ncaa is not None
        for folder in (config.root, config.mlb, config.comparisons, config.inbox, config.ncaa):
            if folder and (state.is_relative_to(folder) or folder.is_relative_to(state)):
                raise ValueError('Separate Operations state from inputs')
        for name in ('recovery-3a', 'elway-watch'):
            directory = safe_path(state, name)
            directory.mkdir(mode=0o700, exist_ok=True)
            if any(p.is_symlink() for p in directory.iterdir()):
                raise ValueError('Aliased Operations state')
        self.recovery = Recovery(state/'recovery-3a', safe_path(config.comparisons, 'refresh.lock'))
        with self.recovery.db():
            pass
        self.dashboard = Dashboard(workflow, support=config.ncaa or state/'support',
                                   state=state/'elway-watch', mlb_state=state/'mlb-operations')
        self.preload = Preload(workflow, self.recovery, lambda: reader.render({}))
        workflow.preload = self.preload
        self._lock = Lock()

    def writer_busy(self):
        return writer_busy(self.recovery)

    def startup(self):
        self.preload.request('startup')
        self.collect()

    def collect(self):
        with self._lock:
            self.dashboard.collect()

    def check_workbook(self, *, prepare, generate):
        with self._lock:
            self.dashboard.watch.check(prepare=prepare, generate=generate)
            return self.dashboard.watch.latest

    def render(self, token):
        with self._lock:
            page = self.dashboard.render()
            page = page.replace(b'Mac Mini ', b'Offline snapshot ', 1)
            if not self.has_ncaa:
                page = page.replace(b'<a href="/ncaa">NCAA</a>', b'')
            workbook, snapshot = self.workbook_status, self.snapshot_status
            activity = ('No background jobs are running here.' if workbook is None else
                        'Private lifecycle · Workbook ' + escape(workbook)
                        + ' · Operations ' + escape(snapshot or 'Stopping'))
            note = ('<p>Offline review. Recovery changes apply only to this private state. '
                    + activity + '</p>'
                    '<p><strong>NFL Performance preload</strong> · '
                    + escape(self.preload.status) + '</p>')
            panel = self.recovery.panel(token)
            heading = b'<h1>Operations</h1>'
            return page.replace(heading, heading + (note + panel).encode(), 1)
