"""Offline parity for canonical and exceptional archived schedule bundles."""
from copy import deepcopy
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import nfl_forecast_import as base
import nfl_performance_sources as sources
import nfl_schedule as schedule
from nfl_performance import Performance
from nfl_refresh_replay import RefreshPerformance
from tests.test_nfl_comparison_board import ID, source
from tests.test_nfl_performance import Clock, game


class ScheduleReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        clock = Clock()
        self.engine = Performance.initialize(tmp.name, 'offline fixture', clock)
        self.refresh = RefreshPerformance(tmp.name, clock)

    def capture(self, value, status=200):
        return self.engine.observe_results(2026, 1, lambda _: (status, source([value])))

    def test_one_parse_and_distinct_outcome_rules(self):
        value = game(True, 31)
        value['summary']['phase'] = 'FINAL_OVERTIME'
        event = self.capture(value)
        with patch.object(schedule, 'parse_details', wraps=schedule.parse_details) as parse, \
             patch.object(self.refresh, 'bundle', side_effect=AssertionError('unexpected disk replay')):
            legacy = self.refresh.decode(event)
            current = self.refresh.decode(event, outcome_rule=sources.OVERTIME_OUTCOME_RULE)
            parse.assert_called_once()
        self.assertEqual(legacy['rows'], current['rows'])
        self.assertIsNone(legacy['outcomes'][ID]['payout'])
        self.assertEqual(current['outcomes'][ID]['payout'], '1')

    def test_compact_input_preserves_incomplete_summary_diagnostics(self):
        for summary in (None, {}, {'unknown': 1}, {'gameId': ID}, game(True)['summary']):
            value = game()
            value['summary'] = summary
            del value['homeTeam']['id']
            raw = source([value])
            rows, compact = sources.schedule_inputs(raw, 2026, 1)
            self.assertEqual(rows, schedule.parse(raw, 2026, 1))
            self.assertEqual(sources.outcomes_from_games(compact), sources.outcomes(raw, 2026, 1))

    def test_extra_and_missing_files_keep_filesystem_semantics(self):
        event = self.capture(game(True))
        expected = self.engine.decode(event)
        files = event['payload']['files']
        files['extra.json'] = self.engine.blob(b'{}')
        with patch.object(self.engine, 'bundle', wraps=self.engine.bundle) as bundle:
            self.assertEqual(self.engine.decode(event), expected)
            bundle.assert_called_once()
        del files['started.json']
        with self.assertRaises(FileNotFoundError):
            self.engine.decode(event)

    def test_warm_parse_cannot_mask_invalid_receipts(self):
        original = self.capture(game(True))
        self.refresh.decode(original)
        for name, change, reason in [
                ('started.json', {'started_at': 'invalid'}, 'start receipt'),
                ('receipt.json', {'rows': []}, 'differs from raw'),
                ('receipt.json', {'week': 2}, 'identity mismatch'),
                ('receipt.json', {'completed_at': '2099-01-01T00:00:00Z'}, 'chronology mismatch')]:
            with self.subTest(reason=reason):
                event = deepcopy(original)
                refs = event['payload']['files']
                receipt = json.loads(self.engine.raw(refs[name]))
                receipt.update(change)
                refs[name] = self.engine.blob(base.encode(receipt))
                with self.assertRaisesRegex(ValueError, reason):
                    self.refresh.decode(event)

    def test_failed_capture_still_checks_every_blob(self):
        event = self.capture(game(), 503)
        self.assertEqual(self.refresh.decode(event), {'error': 'Schedule request failed'})
        key = event['payload']['files']['started.json']
        (self.engine.root/'blobs'/key).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'Source digest mismatch'):
            self.refresh.decode(event)
