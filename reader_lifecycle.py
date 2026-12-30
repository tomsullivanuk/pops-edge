"""Explicit lifetime for a private reader, with caller-supplied workbook effects."""
from contextlib import contextmanager, ExitStack
import fcntl
import os
from threading import Event, Thread
import time


@contextmanager
def _ownership(ops):
    # Lock the existing directories themselves. No replaceable PID file, no
    # stale lock cleanup after a crash. Reject even a partially shared install.
    with ExitStack() as stack:
        for path in (ops.state, ops.recovery.writer.parent):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError('Reader lifecycle already owned') from exc
        yield


class _Schedule:
    """Run once when due. Never catch up missed opportunities in a burst."""
    def __init__(self, ops, prepare, generate):
        self.ops = ops
        self.prepare, self.generate = prepare, generate
        self.workbook = self.snapshot = 0

    def step(self, now):
        ops = self.ops
        if now >= self.workbook:
            self.workbook = now + 60
            try:
                if ops.writer_busy():
                    ops.dashboard.watch.pending = None
                    ops.workbook_status = 'Busy · waiting for writer'
                else:
                    status = ops.check_workbook(prepare=self.prepare, generate=self.generate)
                    ops.workbook_status = status[1]
            except Exception as exc:
                ops.workbook_status = 'Attention · ' + type(exc).__name__
        if now >= self.snapshot:
            self.snapshot = now + 120
            try:
                ops.collect()
                ops.snapshot_status = 'Collected'
            except Exception as exc:
                # Keep the previous snapshot timestamp. It must age normally.
                ops.snapshot_status = 'Attention · ' + type(exc).__name__
        return min(self.workbook, self.snapshot)


@contextmanager
def running(server, *, prepare, generate):
    """Own a saved_reader server until its caller drains it. No live bindings.

    Supply synchronous effects or the workflow's writer-tracked dispatch.
    Call inside the server context so workers finish before cache teardown.
    """
    ops = server.RequestHandlerClass.ops
    if ops is None or not callable(prepare) or not callable(generate):
        raise ValueError('Operations and explicit workbook effects required')
    with _ownership(ops):
        stop = Event()
        preload = ops.preload
        schedule = _Schedule(ops, prepare, generate)

        def monitor():
            while not stop.is_set():
                due = schedule.step(time.monotonic())
                stop.wait(max(0, due - time.monotonic()))

        def consume():
            while not stop.is_set():
                preload.ready.wait()
                if stop.is_set():
                    return
                if not preload.step() and preload.ready.is_set():
                    stop.wait(1)  # busy writer, retain the same request

        # Do not count an observation before shutdown toward a stable pair.
        ops.dashboard.watch.pending = None
        ops.workbook_status = ops.snapshot_status = 'Starting'
        workers = []
        try:
            preload.request('startup')
            for target in (monitor, consume):
                thread = Thread(target=target, daemon=False, name='reader-' + target.__name__)
                thread.start()
                workers.append(thread)
            yield ops
        finally:
            stop.set()
            preload.ready.set()
            for thread in workers:
                thread.join()
            # An accepted asynchronous generation owns its writer until release.
            # A new owner always reads current reports once at startup.
            while preload.workflow._writer_handle is not None:
                time.sleep(.05)
            ops.workbook_status = ops.snapshot_status = None
