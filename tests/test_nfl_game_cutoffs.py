import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

import nfl_refresh
import nfl_schedule
from nfl_performance import GAME_PROTOCOL, Performance
from performance_reader import NFLReader
from tests.test_nfl_performance import Clock, Transport, book, game, source
from tests.test_nfl_refresh import workbook


def schedule_page(games, week):
    packet = json.loads(source(games).decode().split('push(')[1].split(')</script>')[0])
    query = json.loads(packet[1].split(':', 1)[1])
    query['queryKey'][1]['week'] = week
    packet[1] = '0:' + json.dumps(query) + '\n'
    return ('<script>self.__next_f.push(' + json.dumps(packet) + ')</script>').encode()


class GameCutoffs(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.engine = Performance.initialize(self.tmp.name, 'fixture', self.clock)
        self.transport = Transport()

    def configure(self, games, week):
        self.engine.observe_results(2026, week, lambda _: (200, schedule_page(games, week)))
        self.engine.activate_game_cutoffs(2026, week, 'offline test')

    def capture(self, games, week, raw, **kwargs):
        return self.engine.refresh(raw, 'fixture.xlsx', 2026, week, market_transport=self.transport,
                                   schedule_transport=lambda _: (200, schedule_page(games, week)), **kwargs)

    def test_week_10_and_thanksgiving(self):
        for week, count, opener, later, refresh in (
                (10, 14, '2026-11-13T01:15:00Z', '2026-11-15T18:00:00Z', '2026-11-13T17:21:00Z'),
                (12, 16, '2026-11-26T01:00:00Z', '2026-11-26T18:00:00Z', '2026-11-26T14:23:00Z')):
            with self.subTest(week=week), TemporaryDirectory() as folder:
                self.engine = Performance.initialize(folder, 'fixture', self.clock)
                names = list(nfl_schedule.NAMES.values())
                games = []
                for i in range(count):
                    g = game()
                    g.update(id=str(UUID(int=i+1)), week=week, time=later if i else opener)
                    g['homeTeam']['fullName'], g['awayTeam']['fullName'] = names[2*i:2*i+2]
                    games.append(g)
                self.configure(games, week)
                self.clock.value = refresh
                self.capture(games, week, workbook(lambda s: setattr(s['A6'], 'value', str(week))))
                r = self.engine.save_report(2026, week, self.clock())
                self.assertEqual((r['protocol'], r['population'], r['open_games']), (GAME_PROTOCOL, count, count-1))
                self.assertEqual(r['coverage']['missed-baseline'], 1)
                self.assertEqual(r['paired_games'], 0)  # No fixture market for these games.
                self.assertEqual(sum(bool(g['selected_import']) for g in r['games']), count-1)
                self.assertEqual(self.engine.replay_report(Path(folder)/'reports'/(r['report_id']+'.json')), r)
                reader = NFLReader(folder)
                self.assertIn(b'Per-game kickoff', reader.render({}))
                self.clock.value = Clock.value

    def test_newer_release_only_for_open_game(self):
        later = game()
        early = game()
        early.update(id=str(UUID(int=1)), time='2026-09-09T17:00:00Z')
        early['homeTeam']['fullName'] = 'Buffalo Bills'
        early['awayTeam']['fullName'] = 'New York Jets'
        games = [early, later]
        self.configure(games, 1)
        first = book()
        self.capture(games, 1, first)
        r = self.engine.report(2026, 1, self.clock())
        initial = r['games'][0]['selected_import']
        self.assertTrue(initial)
        self.clock.value = '2026-09-09T18:00:00Z'
        newer = book(.59, 'Updated September 9, 2026 at 12:00 PM EDT')
        self.transport.fail = True
        self.capture(games, 1, newer)
        r = self.engine.report(2026, 1, self.clock())
        a, b = r['games']
        self.assertEqual(a['selected_import'], initial)
        self.assertNotEqual(b['selected_import'], initial)
        self.assertIsNone(b['kalshi'])
        self.transport.fail = False
        self.capture(games, 1, newer, retry=True)
        b = self.engine.report(2026, 1, self.clock())['games'][1]
        self.assertEqual(b['kalshi']['value'], '0.56')
        self.assertTrue(b['kalshi']['retry'])
        self.assertEqual(self.capture(games, 1, newer)['kind'], 'duplicate')
        workflow = nfl_refresh.Workflow(self.tmp.name)
        with patch.object(self.engine, 'observe_results'), patch.object(nfl_refresh.kalshi, 'utc', self.clock):
            self.assertEqual(workflow.automatic_comparison_week(self.engine, 2026, [1]), 1)
            workflow.performance_summary(self.engine, 2026, 1)
            self.assertIn('1 open, 1 closed', workflow.performance_status['message'])

    def test_activation_rejects_started_week(self):
        self.engine.observe_results(2026, 1, lambda _: (200, source([game()])))
        self.clock.value = '2026-09-10T00:20:00Z'
        with self.assertRaisesRegex(ValueError, 'already started'):
            self.engine.activate_game_cutoffs(2026, 1, 'fixture')

    def test_request_finishing_at_kickoff_and_unresolved_neighbor(self):
        games = [game()]
        self.configure(games, 1)
        neighbor = game()
        neighbor.update(id=str(UUID(int=1)), time=None)
        neighbor['homeTeam']['fullName'] = 'Buffalo Bills'
        neighbor['awayTeam']['fullName'] = 'New York Jets'
        games.append(neighbor)
        real = self.transport
        def crossing(route, params):
            result = real(route, params)
            if route.endswith('/orderbook'):
                self.clock.value = '2026-09-10T00:20:00Z'
            return result
        self.transport = crossing
        self.capture(games, 1, book())
        r = self.engine.report(2026, 1, self.clock())
        self.assertEqual(r['unresolved_games'], 1)
        self.assertEqual(r['open_games'], 0)
        self.assertTrue(any('outside game cutoff' in row['issues'][-1].lower() for row in r['games']))
        self.assertFalse(any(row['kalshi'] for row in r['games']))
        games[0]['time'] = '2026-09-14T00:20:00Z'
        self.engine.observe_results(2026, 1, lambda _: (200, schedule_page(games, 1)))
        self.assertEqual(self.engine.report(2026, 1, self.clock())['open_games'], 0)

    def test_frozen_game_scores_and_legacy_report_replays(self):
        self.engine.observe_results(2026, 1, lambda _: (200, source([game()])))
        legacy = self.engine.save_report(2026, 1, self.clock())
        self.configure([game()], 1)
        self.capture([game()], 1, book())
        self.clock.value = '2026-09-10T04:00:00Z'
        self.engine.observe_results(2026, 1, lambda _: (200, source([game(True)])))
        final = self.engine.save_report(2026, 1, self.clock())
        self.assertEqual(final['paired_games'], 1)
        for report in (legacy, final):
            path = Path(self.tmp.name)/'reports'/(report['report_id']+'.json')
            self.assertEqual(self.engine.replay_report(path), report)

    def test_normal_automatic_refresh_and_performance_page(self):
        import nfl_refresh as app
        import retrieve_kalshi_nfl as kalshi
        from tests.test_nfl_activity import raw, trade
        with TemporaryDirectory() as folder:
            flow = app.Workflow(folder)
            self.engine = Performance.initialize(flow.data/'performance', 'fixture', self.clock)
            self.configure([game()], 1)
            (flow.inbox/'forecast.xlsx').write_bytes(book())
            (flow.inbox/'activity.csv').write_bytes(raw([dict(trade(), Original_Date='2026-09-09T15:00:00Z')]))
            files = flow.catalog()['files']
            payload = {key: {'id': next(f['id'] for f in files if f['kind'] == kind)}
                       for key, kind in [('forecast', '.xlsx'), ('activity', '.csv')]}
            capture_schedule = nfl_schedule.capture
            capture_market = kalshi.capture
            def local_schedule(store, season, week, **kwargs):
                return capture_schedule(store, season, week, transport=lambda _: (200, source([game()])), clock=self.clock)
            def local_market(store, start, end, **kwargs):
                kwargs.update(transport=self.transport, clock=self.clock)
                return capture_market(store, start, end, **kwargs)
            engine_class = app.RefreshPerformance
            with patch.object(app, 'RefreshPerformance', side_effect=lambda *a, **kw: engine_class(*a, clock=self.clock, **kw)), \
                 patch.object(nfl_schedule, 'capture', side_effect=local_schedule), \
                 patch.object(kalshi, 'capture', side_effect=local_market), \
                 patch.object(kalshi, 'utc', self.clock), patch.object(app.threading, 'Thread') as thread:
                flow.generate(payload)
                flow.run(*thread.call_args.kwargs['args'])
            self.assertIn('1 open, 0 closed', flow.performance_status['message'])
            self.assertIn('1 of 1 games have paired', flow.performance_status['message'])
            self.assertIn(b'Per-game kickoff', NFLReader(self.engine.root).render({}))
