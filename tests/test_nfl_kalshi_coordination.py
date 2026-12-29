from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import kalshi_client as gate
import retrieve_kalshi_nfl as nfl
from tests.test_kalshi_nfl_retrieval import Fake, market

DAY = '2026-09-09'
AT = DAY + 'T16:00:00Z'


class Coordination(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(gate, 'ROOT', self.root / 'gate'))
        self.read = self.enterContext(patch.object(gate, '_read', return_value=(200, b'{}', {})))
        self.discovery = {}
        self.fake = Fake()

    def capture(self, at=AT):
        return nfl.capture(self.root, DAY, DAY, self.fake, lambda: at, discovery=self.discovery)

    def test_shared_catalog_fresh_books_and_expiration(self):
        first, original = self.capture()
        self.fake.book = dict(orderbook_fp=dict(yes_dollars=[['0.4','10']],no_dollars=[['0.5','10']]))
        second, shared = self.capture(DAY + 'T16:01:00Z')
        self.assertEqual(len(self.fake.calls), 4)
        self.assertEqual(shared['discovery_source'], first.name)
        self.assertEqual(shared['request_count'], 1)
        self.assertEqual(shared['shared_requests'], 2)
        self.assertEqual(shared['rows'][0]['metadata_received_at'], AT)
        self.assertEqual(shared['rows'][0]['book_received_at'], DAY + 'T16:01:00Z')
        self.assertNotEqual(original['rows'][0]['offers'], shared['rows'][0]['offers'])
        for name in ('response-001.body','response-002.body','response-001.json','response-002.json'):
            self.assertEqual((first/name).read_bytes(), (second/name).read_bytes())
        self.assertEqual(nfl.replay(second), shared)
        (second/'shared-discovery.json').write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'discovery receipt'):
            nfl.replay(second)
        _, later = self.capture(DAY + 'T16:01:01Z')
        self.assertNotIn('shared_requests', later)
        self.assertEqual(len(self.fake.calls), 7)

    def test_incomplete_catalog_and_partial_slice_never_seed_reuse(self):
        self.fake = Fake(pages=[dict(markets=[market()], cursor='a'), dict(markets=[], cursor='a')])
        self.assertEqual(self.capture()[1]['state'], 'failed')
        self.assertFalse(self.discovery)
        self.fake = Fake(book=OSError('offline'))
        self.assertEqual(self.capture()[1]['state'], 'partial')
        self.assertFalse(self.discovery)

    def test_paged_chain_and_backwards_clock(self):
        self.fake = Fake(pages=[dict(markets=[], cursor='abc'), dict(markets=[market()], cursor='')])
        self.capture()
        run, summary = self.capture()
        self.assertEqual(nfl.replay(run)['shared_requests'], 3)
        self.assertEqual(summary['request_count'], 1)
        self.assertNotIn('shared_requests', self.capture(DAY + 'T15:59:59Z')[1])

    def test_one_dispatch_per_attempt_and_rate_limited_retries(self):
        with gate.observation('fixture'):
            self.assertEqual(nfl.public_get('/markets', {}), (200, b'{}'))
            with self.assertRaisesRegex(gate.LocalHold, 'duplicate'):
                nfl.public_get('/markets', {})
        with gate.observation('fixture', attempt=1):
            nfl.public_get('/markets', {})
        self.assertEqual(self.read.call_count, 2)
        with closing(sqlite3.connect(gate.ROOT/'requests.sqlite')) as db:
            times = [r[0] for r in db.execute('SELECT sent FROM calls WHERE sent IS NOT NULL ORDER BY sent')]
            self.assertGreaterEqual(times[1]-times[0], gate.GAP - 0.00001)

    def test_cooldown_shared_by_new_runs(self):
        self.read.return_value = (429, b'busy', {'Retry-After':'120'})
        self.assertEqual(nfl.public_get('/markets', {})[0], 429)
        with gate.observation('second'):
            with self.assertRaisesRegex(gate.LocalHold, 'cooldown'):
                nfl.public_get('/series/'+nfl.SERIES, {})
        self.read.assert_called_once()

    def test_expired_parent_and_storage_failure_send_nothing(self):
        with gate.observation('parent', deadline=time.time()-1):
            run, summary = nfl.capture(self.root, DAY, DAY)
        self.assertEqual(summary['state'], 'failed')
        self.assertEqual(nfl.replay(run), summary)
        with patch.object(gate, 'ROOT', Path(__file__)):
            with self.assertRaisesRegex(gate.LocalHold, 'storage'):
                nfl.public_get('/markets', {})
        self.read.assert_not_called()

    def test_wrong_origin_and_private_routes_rejected(self):
        with self.assertRaises(ValueError):
            gate.get('NFL', 'https://example.org/trade-api/v2/markets', timeout=1, limit=100)
        with self.assertRaises(ValueError):
            nfl.public_get('/portfolio/orders', {})
        self.read.assert_not_called()
