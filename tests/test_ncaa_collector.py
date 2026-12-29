import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

import ncaa_collect as n
import ncaa_maintenance as maintenance


class Pilot(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        header = ('program_id,division,conference,espn_id,location,display_name,espn_code,'
                  'kalshi_label,kalshi_suffix,example_ticker\n')
        rows = ''.join(f'MBB-{i:04},D1,League,{i},{i},{i},T{i},,,\n' for i in range(1,366))
        self.reg = n.Registry((header+rows).encode())
        self.clock = lambda: datetime(2026, 12, 22, 12, tzinfo=timezone.utc)

    def test_coverage(self):
        def saved(url):
            if url.startswith(n.API):
                return 200, b'{"markets":[],"cursor":""}'
            if 'dates=20261225' in url:
                return 503, b'unavailable'
            return 200, b'{"events":[]}'
        folder, report = n.collect(self.root, saved, registry_bytes=self.reg.raw, clock=self.clock)
        self.assertEqual(len(report['days']), 8)
        self.assertIsNone(report['days']['2026-12-25'])
        self.assertEqual(report['blocked_schedules'], ['schedule-2026-12-25'])
        self.assertEqual(report['authority'], 'none')
        self.assertEqual((folder/'schedule-2026-12-25.raw').read_bytes(), b'unavailable')
        self.assertEqual(json.loads((folder/'report.json').read_bytes()), report)

    def test_retry_and_duplicate(self):
        recovery = Mock()
        transport = Mock(side_effect=[(503, b'first'), (200, b'{"x":1,"x":2}')])
        capture = n.Capture(self.root, transport, self.clock, self.reg.raw, recovery)
        with self.assertRaisesRegex(ValueError, 'duplicate JSON'):
            capture.read('schedule-day', 'fixture')
        self.assertEqual((capture.folder/'retries/schedule-day.raw').read_bytes(), b'first')
        self.assertTrue(json.loads((capture.folder/'schedule-day.json').read_bytes())['retry'])
        self.assertEqual(capture.retry_budget, 2)
        with self.assertRaisesRegex(ValueError, 'archive conflict'):
            n.preserve(self.root/'registries', self.reg.digest+'.csv', b'other')

    def test_repeat_pair(self):
        def game(eid):
            return dict(id=eid, tip=self.clock().isoformat(),
                        home=dict(id='1', location='1', name='1'), away=dict(id='2', location='2', name='2'))
        event = n.SERIES+'-26DEC22AB'
        markets = {event+'-'+key: dict(event=event, team=key) for key in '12'}
        games = [game('a')]
        n.candidates(games, markets, self.reg)
        self.assertEqual(games[0]['candidate_home_yes'], event+'-1')
        games.append(game('b'))
        n.candidates(games, markets, self.reg)
        for g in games:
            self.assertNotIn('candidate_home_yes', g)
            self.assertEqual(g['match'], 'ambiguous')

    def test_registry_stale_base(self):
        (self.root/'collector').mkdir()
        path = self.root/'collector'/maintenance.CSV
        path.write_bytes(b'original')
        with self.assertRaisesRegex(ValueError, 'Registry changed'):
            maintenance.propose(self.root, dict(base='other'), self.clock())
        self.assertEqual(path.read_bytes(), b'original')

    def test_invalid_registry_before_output(self):
        with self.assertRaises(ValueError):
            n.collect(self.root, Mock(), registry_bytes=b'bad')
        self.assertEqual(list(self.root.iterdir()), [])
