from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import uuid

from nfl_performance import Performance
from nfl_refresh import Workflow
import nfl_schedule
from tests.test_nfl_comparison_board import source
from tests.test_nfl_performance import AFTER, BEFORE, Clock, game
from tests.test_nfl_starting_cohort import games


class CompletedWeeks(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clock = Clock()
        self.engine = Performance.initialize(tmp.name, 'offline fixture', self.clock)
        self.clock.value = AFTER

    def observe(self, *values, status=200):
        return self.engine.observe_results(2026, 1, lambda _: (status, source(list(values))))

    def complete(self):
        return self.engine.completed_weeks(self.clock())

    def test_final_without_quotes_then_explicit_correction(self):
        self.observe(game())
        self.assertFalse(self.complete())
        value = game(True)
        value['summary']['phase'] = 'FINAL_OVERTIME'
        self.observe(value)
        self.assertEqual(self.complete(), {(2026, 1)})
        self.assertFalse(self.engine.completed_weeks(BEFORE))
        self.observe(game())
        self.assertFalse(self.complete())
        self.observe(game(True))
        self.assertTrue(self.complete())
        self.observe(game(True), status=503)
        self.assertFalse(self.complete())

    def test_late_attachment_cannot_rescue_early_response(self):
        self.clock.value = '2026-09-10T00:21:00Z'
        with TemporaryDirectory() as tmp:
            folder, _ = nfl_schedule.capture(tmp, 2026, 1,
                transport=lambda _: (200, source([game(True)])), clock=self.clock)
            self.clock.value = AFTER
            self.engine.record_schedule_capture(folder, 2026, 1)
        self.assertFalse(self.complete())

    def test_missing_game_keeps_week_active(self):
        self.observe(game(), games()[1])
        self.observe(game(True))
        self.assertFalse(self.complete())

    def test_replaced_id_keeps_week_active(self):
        earlier = game()
        earlier['id'] = str(uuid.uuid4())
        self.observe(earlier)
        self.observe(game(True))
        self.assertFalse(self.complete())

    def test_unsupported_and_postponed(self):
        value = game(True)
        value['status'] = 'POSTPONED'
        self.observe(value)
        self.assertFalse(self.complete())

    def test_reverify_even_old_blobs(self):
        old = self.observe(game())
        self.observe(game(True))
        self.assertTrue(self.complete())
        (self.engine.root / 'blobs' / old['payload']['files']['source.html']).write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError, 'digest mismatch'):
            self.complete()

    def test_selection_skips_only_completed_weeks(self):
        with TemporaryDirectory() as tmp:
            workflow = Workflow(tmp)
            engine = Mock()
            engine.completed_weeks.return_value = {(2026, 1), (2025, 2)}
            engine.report.return_value = dict(cutoff='known', frozen=False)
            with patch('nfl_refresh.kalshi.utc', self.clock):
                self.assertEqual(workflow.automatic_comparison_week(engine, 2026, [2]), 2)
            engine.completed_weeks.assert_called_once_with(AFTER)
            engine.observe_results.assert_called_once_with(2026, 2)
            engine.report.assert_called_once_with(2026, 2, AFTER)
