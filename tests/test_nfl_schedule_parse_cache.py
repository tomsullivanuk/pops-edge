from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from nfl_performance import Performance
from nfl_refresh_replay import RefreshPerformance
import nfl_schedule_parse_cache as cache
from performance_reader import NFLReader
from tests.test_nfl_comparison_board import source
from tests.test_nfl_performance import Clock, game


class DiskParses(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.root = self.data / 'performance'
        self.base = Performance.initialize(self.root, 'offline fixture', Clock())
        self.event = self.base.observe_results(2026, 1, lambda _: (200, source([game(True)])))
        self.expected = self.base.decode(self.event)

    def engine(self):
        engine = RefreshPerformance(self.root, schedule_cache_data=self.data)
        self.addCleanup(engine.schedule_cache.close)
        return engine

    def decode(self, engine):
        result = engine.decode(self.event)
        self.assertEqual(result, self.expected)
        return result

    def test_default_and_inside_evidence_inert(self):
        self.decode(RefreshPerformance(self.root))
        self.assertIsNone(cache.optional_cache(self.root, self.root))
        for data in (None, self.root):
            reader = NFLReader(self.root, schedule_cache_data=data)
            try:
                engine = reader.cache.prepare()
                self.decode(engine)
                self.assertIsNone(engine.schedule_cache)
            finally:
                reader.cache.clear()
        self.assertFalse(list(self.data.rglob('derived-cache')))

    def test_cold_warm_concurrent_and_tampered(self):
        first = self.engine()
        self.decode(first)['rows'].clear()
        self.assertEqual(first.schedule_cache.stats['write'], 1)
        second = self.engine()
        self.assertFalse(second.schedule_cache.writable)
        self.decode(second)
        self.assertEqual(second.schedule_cache.stats['hit'], 1)
        path, = self.data.glob('derived-cache/*/entries/*.json')
        path.write_bytes(b'corrupt')
        third = self.engine()
        self.decode(third)
        self.assertEqual(third.schedule_cache.stats['rejected'], 1)
        self.assertEqual(path.read_bytes(), b'corrupt')

    def test_missing_key_no_recreation(self):
        engine = self.engine()
        self.decode(engine)
        key, = self.data.glob('cache-control/*.key')
        key.unlink()
        engine.schedule_cache.close()
        other = self.engine()
        self.decode(other)
        self.assertFalse(key.exists())
        self.assertEqual(other.schedule_cache.stats['disabled'], 1)

    def test_corrupt_evidence_still_fails(self):
        self.decode(self.engine())
        key = self.event['payload']['files']['source.html']
        (self.root / 'blobs' / key).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'digest mismatch'):
            self.decode(self.engine())

    def test_symlink_is_never_followed(self):
        (self.data / 'derived-cache').symlink_to(self.root)
        engine = self.engine()
        self.decode(engine)
        self.assertFalse((self.root / 'schedule-parses-v1').exists())
        self.assertEqual(engine.schedule_cache.stats['disabled'], 1)

    def test_capacity_and_stable_memory(self):
        with patch.object(cache, 'MAX_ENTRIES', 1):
            engine = self.engine()
            engine.MAX_ENTRIES = 1
            self.decode(engine)
            original = list(engine._parses)
            self.assertEqual(engine.parsed(str, 10), '10')
            self.assertEqual(list(engine._parses), original)
            self.assertEqual(engine.schedule_cache.stats['capacity'], 1)

    def test_context_change_is_a_miss(self):
        self.decode(self.engine())
        other = self.engine()
        with patch.object(cache, 'recursion_context', return_value=[1000, 900, 0]):
            self.decode(other)
        self.assertEqual(other.schedule_cache.stats['miss'], 1)
