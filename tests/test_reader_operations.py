import json
import threading
import time
from dataclasses import replace
from unittest.mock import Mock, patch

import nfl_refresh
import saved_reader
from tests.test_saved_reader import ReaderFixture


class OperationsTests(ReaderFixture):
    def setUp(self):
        super().setUp()
        self.handler = saved_reader.make_handler(self.config, operations=True)
        self.ops = self.handler.ops
        self.preload = self.ops.preload
        self.workflow = self.handler.workflow

    def test_default_and_private_paths(self):
        self.assertIsNone(saved_reader.make_handler(self.config).ops)
        with self.assertRaises(ValueError):
            saved_reader.make_handler(self.config, operations=True, enable_nfl=True)
        with self.assertRaises(ValueError):
            saved_reader.make_handler(replace(self.config, state=self.config.inbox), operations=True)
        with self.assertRaises(ValueError):
            saved_reader.make_handler(self.config, operations=True,
                                      actions={'/api/operations/recovery': Mock()})
        (self.config.state/'elway-watch/events.log').symlink_to(self.config.inbox/'log')
        with self.assertRaises(ValueError):
            saved_reader.make_handler(self.config, operations=True)

    def test_passive_http_and_auth(self):
        with patch('edge_ops.Dashboard.collect', side_effect=AssertionError), \
             patch('edge_ops.Watch.check', side_effect=AssertionError), \
             patch('reader_operations.Preload.step', side_effect=AssertionError):
            self.start(operations=True)
            for _ in range(2):
                status, body = self.request('/operations')
                self.assertEqual(status, 200)
                for label in [b'Offline review', b'NFL Performance preload', b'Waiting for startup', b'Resume recovery',
                              b'ELWAY inbox', b'Watchdog check pending']:
                    self.assertIn(label, body)
            url = '/api/operations/recovery'
            data = b'{"enabled":true}'
            for headers in (self.auth[:-2]+self.auth[-1:], self.auth+self.auth[-2:-1],
                            [('Host', 'wrong')]+self.auth[1:]):
                self.assertEqual(self.request(url, data, headers)[0], 403)
            self.assertEqual(self.request(url, data, self.auth, 'PUT')[0], 405)
            self.assertEqual(self.request(url, b'{"enabled":1}', self.auth)[0], 400)
            self.assertFalse(self.ops.recovery.enabled())
            for _ in range(2):
                self.assertEqual(self.request(url, data, self.auth)[0], 200)
            self.assertIn(b'Pause recovery', self.request('/operations')[1])
            self.assertEqual(self.request(url, b'{"enabled":false}', self.auth)[0], 200)
            self.assertFalse(self.ops.recovery.enabled())

    def test_startup_and_overdue(self):
        with patch.object(time, 'time', return_value=1800000000):
            self.ops.startup()
        self.assertEqual(self.preload.pending, 'startup')
        with patch.object(time, 'time', return_value=1800000361):
            body = self.ops.render('a'*64)
            self.assertIn(b'Snapshot overdue', body)
            self.assertIn(b'incomplete records', body)
        self.assertEqual(self.preload.pending, 'startup')

    def test_wait_coalesce_and_concurrent_request(self):
        p = self.preload
        p.request('startup')
        with self.workflow.lock:
            self.assertFalse(p.step())
        self.workflow._writer_handle = object()
        self.assertFalse(p.step())
        self.workflow._writer_handle = None
        entered, release = threading.Event(), threading.Event()

        def read():
            entered.set()
            release.wait(3)
            return b'1 of 1 saved games shown.'

        p.read = Mock(side_effect=read)
        results = []
        worker = threading.Thread(target=lambda: results.append(p.step()))
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            p.request('NFL refresh')
            p.request('NFL refresh')
            self.assertFalse(p.step())
        finally:
            release.set()
            worker.join(3)
        self.assertEqual(results, [True])
        self.assertTrue(p.step())
        self.assertFalse(p.step())
        self.assertEqual(p.read.call_count, 2)

    def test_only_completed_refresh_queues(self):
        for state in ('attention', 'running', 'complete'):
            self.workflow.status = {'state': state}
            with patch.object(nfl_refresh.Workflow, 'run', return_value=123):
                self.assertEqual(self.workflow.run(), 123)
            self.assertEqual(self.preload.pending, 'NFL refresh' if state == 'complete' else None)
        self.preload.pending = None
        with patch.object(nfl_refresh.Workflow, 'run', side_effect=ValueError):
            with self.assertRaises(ValueError):
                self.workflow.run()
        self.assertIsNone(self.preload.pending)

    def test_failure_pause_and_bounded_retry(self):
        p = self.preload
        p.read = Mock(return_value=b'no validated games')
        p.request('startup')
        self.assertFalse(p.step())
        self.assertEqual(p.read.call_count, 1)
        self.assertIn(b'Could not preload', self.ops.render('a'*64))
        self.ops.recovery.writer.touch()
        self.ops.recovery.switch({'enabled': True})
        with patch.object(time, 'sleep'):
            for _ in range(2):
                p.request('NFL refresh')
                self.assertFalse(p.step())
        self.assertEqual(p.read.call_count, 4)
        self.assertFalse(p.step())

    def test_workbook_claim_and_restart(self):
        w = self.workflow
        deny = Mock(side_effect=AssertionError)
        generate = Mock()
        state = self.config.state/'elway-watch'
        def check(ops):
            return ops.check_workbook(prepare=deny, generate=generate)[1]
        self.assertEqual(check(self.ops), 'Attention')
        (state/'baseline.json').write_text(json.dumps(dict(baseline=1, known=[])))
        pick = {k: dict(name=name, state='ready', id=k, fingerprint=k[0]*64, modified_ns=2)
                for k, name in [('forecast','ELWAY.xlsx'), ('activity','activity.csv')]}
        with patch('nfl_inbox.newest', return_value=pick), \
             patch.object(w, 'performance_config', return_value={'enabled':True}), \
             patch.object(w, 'automatic_inputs', return_value=({}, pick)):
            self.assertEqual(check(self.ops), 'Settling')
            self.assertEqual(check(self.ops), 'Started')
            again = saved_reader.make_handler(self.config, operations=True)
            self.assertEqual(check(again.ops), 'Review')
        generate.assert_called_once()
        deny.assert_not_called()
