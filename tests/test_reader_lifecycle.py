from dataclasses import replace
import fcntl
from threading import Event, Thread
import time
from unittest.mock import Mock, patch

import nfl_refresh
import saved_reader
from reader_lifecycle import running, _Schedule
from tests.test_saved_reader import ReaderFixture


def wait_for(condition):
    deadline = time.monotonic() + 4
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError('Lifecycle did not advance')
        time.sleep(.01)


class Lifecycle(ReaderFixture):
    def setUp(self):
        super().setUp()
        self.server = self.open_server(self.config)
        self.ops = self.server.RequestHandlerClass.ops
        self.w = self.server.RequestHandlerClass.workflow
        self.ops.preload.read = Mock(return_value=b'1 saved games shown.')
        self.effects = dict(prepare=Mock(), generate=Mock())

    def open_server(self, config):
        http = saved_reader.server(config, operations=True)
        self.addCleanup(http.server_close)
        return http

    def test_two_owners_and_restart(self):
        other = self.base/'second'
        other.mkdir()
        servers = [self.open_server(replace(self.config, **{name: other}))
                   for name in ('state', 'comparisons')]
        with running(self.server, **self.effects):
            wait_for(lambda: self.ops.snapshot_status == 'Collected')
            self.assertIn(b'Private lifecycle', self.ops.render('a'*64))
            for http in [self.server, *servers]:
                with self.assertRaisesRegex(RuntimeError, 'already owned'):
                    with running(http, **self.effects):
                        self.fail()
        self.ops.dashboard.watch.pending = ('old',)
        with running(self.server, **self.effects):
            wait_for(lambda: self.ops.preload.read.call_count == 2)
            self.assertIsNone(self.ops.dashboard.watch.pending)
        self.assertIsNone(self.ops.workbook_status)
        self.effects['generate'].assert_not_called()

    def test_due_times_failure_visible_and_no_burst(self):
        schedule = _Schedule(self.ops, **self.effects)
        with patch.object(self.ops, 'check_workbook', return_value=(1, 'Watching', '')) as check, \
             patch.object(self.ops, 'collect', side_effect=[OSError('private'), None, None]) as collect:
            self.assertEqual(schedule.step(0), 60)
            page = self.ops.render('x'*64)
            self.assertIn(b'Attention', page)
            self.assertNotIn(b'private</', page)
            for t in (59, 60, 119, 120, 750, 750):
                schedule.step(t)
            self.assertEqual((check.call_count, collect.call_count), (4, 3))
            self.assertEqual(self.ops.snapshot_status, 'Collected')

    def test_busy_writer_release_and_completed_only(self):
        p = self.ops.preload
        handle = self.w.writer()
        self.addCleanup(handle.close)
        with running(self.server, **self.effects):
            wait_for(lambda: p.status.startswith('Waiting for the NFL'))
            wait_for(lambda: 'Busy' in self.ops.workbook_status)
            p.request('NFL refresh')
            p.read.assert_not_called()
            handle.close()
            wait_for(lambda: p.status.startswith('Completed'))
            for result in ('attention', 'complete'):
                self.w._writer_handle = self.w.writer()
                self.w.status = dict(state=result)
                with patch.object(nfl_refresh.Workflow, 'run'):
                    self.w.run()
                if result == 'attention':
                    self.assertIsNone(p.pending)
            wait_for(lambda: p.read.call_count == 2)
        self.assertEqual(p.read.call_count, 2)
        with self.w.writer() as free:
            fcntl.flock(free, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_drain_keeps_ownership_and_allows_dashboard_during_read(self):
        entered, release, stopping = Event(), Event(), Event()
        def read():
            entered.set()
            release.wait(5)
            return b'1 saved games shown.'
        self.ops.preload.read = read
        def own():
            with running(self.server, **self.effects):
                entered.wait(4)
                stopping.set()
        owner = Thread(target=own)
        owner.start()
        try:
            self.assertTrue(stopping.wait(3))
            self.assertTrue(entered.is_set())
            self.assertIn(b'Operations', self.ops.render('x'*64))
            with self.assertRaises(RuntimeError):
                with running(self.server, **self.effects):
                    self.fail()
        finally:
            release.set()
            owner.join(4)
        self.assertFalse(owner.is_alive())
        self.assertIsNone(self.ops.workbook_status)

    def test_missing_effects_and_wrong_mode_rejected(self):
        with self.assertRaises(ValueError):
            with running(self.server, prepare=None, generate=Mock()):
                self.fail()
        with saved_reader.server(self.config) as passive, self.assertRaises(ValueError):
            with running(passive, **self.effects):
                self.fail()

    def test_no_claim_during_contention_or_replay_on_restart(self):
        state = self.config.state/'elway-watch'
        (state/'baseline.json').write_text('{"known":[],"baseline":1}')
        pick = {k: dict(name=name, state='ready', id=k, fingerprint=k[0]*64, modified_ns=2)
                for k, name in [('forecast', 'ELWAY.xlsx'), ('activity', 'activity.csv')]}
        dispatch = self.effects['generate']
        with patch('nfl_inbox.newest', return_value=pick), \
             patch.object(self.w, 'performance_config', return_value={'enabled': True}), \
             patch.object(self.w, 'automatic_inputs', return_value=({}, pick)):
            schedule = _Schedule(self.ops, **self.effects)
            schedule.step(0)
            with self.w.writer():
                schedule.step(60)
            schedule.step(120)
            dispatch.assert_not_called()
            schedule.step(180)
            dispatch.assert_called_once()
            again = self.open_server(self.config).RequestHandlerClass.ops
            _Schedule(again, **self.effects).step(240)
            self.assertEqual(again.workbook_status, 'Review')
            dispatch.assert_called_once()

    def test_legacy_receipt_uses_only_verified_local_workbook(self):
        import json
        import nfl_excel_import as excel
        from edge_ops import refresh_key
        from tests.test_nfl_refresh import workbook

        root = self.w.data
        candidate = excel.prepare(workbook(), 'elway.xlsx', root/'forecasts')
        verified = excel.verify(candidate, 1, 'fixture', root/'forecasts', True)
        key = candidate['source']['source_sha256']
        p = root/'refreshes/old/started.json'
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps(dict(verified='/unavailable/original/' + verified.name)))
        self.assertEqual(refresh_key(root, p), key)
        (root/'forecasts/sources'/key/'source.xlsx').write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            refresh_key(root, p)
        for data in (dict(verified='../invalid.json'), dict(forecast_sha256=key, verified=verified.name)):
            p.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                refresh_key(root, p)
