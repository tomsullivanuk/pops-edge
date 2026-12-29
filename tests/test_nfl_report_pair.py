"""Differential checks for bounded, per-call report and market replay."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from tests import test_nfl_performance as fixtures


class ReportPairTests(unittest.TestCase):
    def setUp(self):
        f = fixtures.PerformanceTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.refresh()
        f.finish()
        self.f = f
        self.engine = f.engine
        self.market = next(e for e in self.engine.events() if e['kind'] == 'market')

    def test_shared_and_two_pass_results_are_identical(self):
        e = self.engine
        with patch.object(e, '_report_inputs', wraps=e._report_inputs) as reads:
            first = self.f.report()
            self.assertEqual(reads.call_count, 1)
            with patch.object(e, 'PAIR_SNAPSHOT_BYTES', 0):
                self.assertEqual(self.f.report(), first)
            self.assertEqual(reads.call_count, 3)
        first['activation'].clear()
        self.assertTrue(self.f.report()['activation'])

    def test_intervening_append_is_visible_only_to_next_report(self):
        e = self.engine
        expected = self.f.report()
        project = e._report_projection
        def append(*args):
            result = project(*args)
            if args[4] is not None:
                e.observe_results(2026, 1, lambda _: (200, fixtures.source([fixtures.game(True, 40)])))
            return result
        with patch.object(e, '_report_projection', append):
            self.assertEqual(self.f.report(), expected)
        self.assertNotEqual(self.f.report()['source_boundary'], expected['source_boundary'])

    def test_reader_retains_memoized_two_pass_path(self):
        from nfl_reader_cache import Replay
        reader = Replay(self.engine.root)
        with patch.object(reader, '_report_inputs', wraps=reader._report_inputs) as reads:
            self.assertEqual(reader.report(2026, 1, self.f.clock()), self.f.report())
            self.assertEqual(reads.call_count, 2)

    def test_market_paths_and_extra_members(self):
        e = self.engine
        with patch.object(e, 'bundle', side_effect=AssertionError('unexpected disk replay')):
            expected = e.decode(self.market)
        extra = deepcopy(self.market)
        extra['payload']['files']['other.json'] = e.blob(b'{}')
        with patch.object(e, 'bundle', wraps=e.bundle) as fallback:
            self.assertEqual(e.decode(extra), expected)
            with patch.object(e, 'MARKET_BUNDLE_BYTES', 0):
                self.assertEqual(e.decode(self.market), expected)
            self.assertEqual(fallback.call_count, 2)

    def test_next_call_detects_corrupt_off_week_market(self):
        self.f.report()
        key = self.market['payload']['files']['response-001.body']
        (self.engine.root/'blobs'/key).write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'Source digest mismatch'):
            self.engine.report(2026, 2, self.f.clock())

    def test_missing_member_rejected_in_both_modes(self):
        del self.market['payload']['files']['response-001.body']
        for limit in (0, self.engine.MARKET_BUNDLE_BYTES):
            with patch.object(self.engine, 'MARKET_BUNDLE_BYTES', limit):
                with self.assertRaises(FileNotFoundError):
                    self.engine.decode(self.market)
