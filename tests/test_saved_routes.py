from datetime import datetime, timedelta
import json
import re
from unittest.mock import patch

import nfl_live as live
import nfl_periodic_view as periodic
import nfl_predictions as predictions
from tests.test_saved_reader import ReaderFixture
from tests.test_nfl_comparison_board import AT, ID, source, market
from tests.test_nfl_performance import book
from tests.test_kalshi_nfl_retrieval import Fake, SERIES, BOOK

NOW = datetime.fromisoformat(AT)


class SavedRoutes(ReaderFixture):
    def test_navigation_without_jobs_or_provider(self):
        with patch.object(predictions.schedule, 'capture', side_effect=AssertionError), patch.object(
                predictions.kalshi, 'capture', side_effect=AssertionError):
            workflow = self.start()
            self.assertIn(b'/operations', self.html)
            self.assertIn(b'/nfl/markets', self.html)
            before = set(self.base.rglob('*'))
            for path, status in [('/operations', 200), ('/nfl/markets', 503),
                                 ('/api/nfl/comparisons/status', 200), ('/api/nfl/sheet-quotes?page=x', 200),
                                 ('/api/nfl/sheet-quotes?page=x&page=y', 400)]:
                self.assertEqual(self.request(path)[0], status)
                self.assertEqual(self.request(path, headers=[('Host','foreign')])[0], 403)
            self.assertEqual(self.request('/api/nfl/comparisons/refresh', b'{"week":1}', self.auth)[0], 405)
            self.assertFalse((workflow.data/'refreshes').exists())
            self.assertEqual(before, set(self.base.rglob('*')))

    def test_comparison_capture_in_isolation_and_page_binding(self):
        workflow = self.start(enable_nfl=True)
        self.assertIn(b'id="compareOnly"', self.html)
        action = '/api/nfl/comparisons/refresh'
        for body in (b'{"week":true}', b'{"week":19}', b'{"week":1,"path":"x"}'):
            self.assertEqual(self.request(action, body, self.auth)[0], 400)
        capture = predictions.schedule.capture
        markets = predictions.kalshi.capture
        fake = Fake(pages=[dict(markets=[market(), market('New England','NE')], cursor='')])
        with patch.object(predictions.source, 'now', return_value=AT), patch.object(
                predictions.kalshi, 'utc', return_value=AT), patch.object(
                predictions, 'datetime', wraps=datetime) as clock, patch.object(
                predictions.schedule, 'capture', side_effect=lambda *a: capture(
                    *a, transport=lambda _: (200,source()), clock=lambda:AT)), patch.object(
                predictions.kalshi, 'capture', side_effect=lambda *a: markets(*a, transport=fake, clock=lambda:AT)):
            clock.now.return_value = NOW
            predictions.excel.prepare(book(), 'fixture.xlsx', workflow.data/'forecasts')
            with workflow.writer():
                self.assertEqual(self.request(action, b'{"week":1}', self.auth)[0], 400)
            self.assertEqual(self.request(action, b'{"week":1}', self.auth)[0], 200)
            self.assertTrue(workflow.lock.acquire(timeout=5))
            workflow.lock.release()
            status = json.loads(self.request('/api/nfl/comparisons/status')[1])
            self.assertEqual(status['state'], 'complete', status)
            self.assertEqual(len(fake.calls), 4)
            self.assertFalse((workflow.data/'performance').exists())
            code, page = self.request('/season')
            self.assertEqual(code, 200)
            self.assertIn(b'id="freshOnly"', page)
            self.assertIn(b'function sortRows()', page)
            self.assertIn(b'/navigation-state.js', page)
            key = re.search(rb'/api/nfl/sheet-quotes[?]page=([0-9a-f]{32})', page)[1].decode()
            self.assertEqual(self.request('/api/nfl/sheet-quotes?page='+key)[0], 400)
            self.assertEqual(len(fake.calls), 4)

    def test_missing_interrupted_and_stale_operations(self):
        folder = self.config.comparisons/'attempts'/'fixture'
        folder.mkdir(parents=True)
        (folder/'started.json').write_text(json.dumps(dict(started_at=AT)))
        workflow = self.start()
        self.assertEqual(json.loads(self.request('/api/nfl/comparisons/status')[1])['state'], 'interrupted')
        root = workflow.data/'periodic-v1'
        root.mkdir()
        (root/'health.json').write_text(json.dumps(dict(at=AT, state='OK', note='<unsafe>')))
        (root/'state.json').write_text(json.dumps(dict(last=AT, weeks={}, closed={}, latest={})))
        page = periodic.operations(workflow.data, NOW.timestamp()+700)
        self.assertIn(b'Overdue', page)
        self.assertIn(b'&lt;unsafe&gt;', page)
        self.assertIn(b'Collection overdue', periodic.market_page(workflow.data, NOW+timedelta(hours=1)))
        self.assertEqual(self.request('/nfl/markets')[0], 200)
        self.assertEqual(self.request('/api/operations/recovery', b'{}', self.auth)[0], 405)
        (root/'health.json').write_text('{')
        self.assertIn(b'Incomplete NFL operations', self.request('/operations')[1])

    def test_saved_quotes_require_verified_books(self):
        data = self.config.root/'Data/NFL'
        folder, receipt = predictions.schedule.capture(data/'schedules', 2026, 1, lambda _: (200,source()), lambda:AT)
        game = dict(receipt['rows'][0], phase=None, final=False)
        page = dict(game, sheet_forecast=AT, outcomes=[dict(team='SEA', payout={'central':'0.65'})])
        pages = {'example':[page]}
        root = data/'periodic-v1'
        name = '20260909T150000-'+'a'*32
        run = root/'runs'/name
        run.mkdir(parents=True)
        calls = []
        def add(kind, route, params, value):
            raw = json.dumps(value).encode()
            (run/f'call-{len(calls):03d}.body').write_bytes(raw)
            calls.append(dict(kind=kind, request=[route,params], status=200, started=AT, end=AT,
                              sha256=live.k.digest(raw)))
        markets = [market(), market('New England','NE')]
        add('discovery', '/series/KXNFLGAME', {}, SERIES)
        add('discovery', '/markets', dict(series_ticker='KXNFLGAME',status='open',limit=1000),
            dict(markets=markets,cursor=''))
        quotes = {}
        for team,m in zip(('SEA','NE'), markets):
            ticker = m['ticker']
            quotes[team] = dict(run=name, ticker=ticker, call=len(calls), received=AT, started=AT,
                                ask='0.65', bid='0.60')
            add('prices', '/markets/'+ticker+'/orderbook', {'depth':100}, BOOK)
        row = dict(game=game, quotes=quotes, errors=[])
        (run/'receipt.json').write_text(json.dumps(dict(start=AT, calls=calls, prices={ID:row})))
        ref = dict(source=folder.name, digest=receipt['raw_sha256'], at=AT, games=[game])
        state = dict(last=AT, closed={}, weeks={'1':ref}, latest={ID:row})
        (root/'state.json').write_text(json.dumps(state))
        def item():
            return live.feed(data, 'example', pages, NOW)['items'][ID]
        self.assertEqual(item()['status'], 'Scheduled')
        self.assertEqual(item()['answers']['SEA']['expires'], NOW.timestamp()+300)
        (run/'call-002.body').write_bytes(b'corrupt')
        self.assertEqual(item()['status'], 'Unavailable')
        self.assertEqual(live.feed(data, 'expired', pages, NOW), {'expired':True})
        with self.assertRaises(ValueError):
            live.feed(data, 'example', pages, NOW+timedelta(seconds=661))
