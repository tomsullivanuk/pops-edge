from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
import json
import nfl_periodic as p
from tests.test_nfl_performance import Clock,Transport,game,source,book,market,AFTER
from nfl_performance import Performance

class Tests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        self.c=Clock()
        self.k=Transport()
        self.k.extra=[market('New England','NE')]
        self.g=game()
        self.nfl=lambda u:(200,source([self.g]))
        self.engine=Performance.initialize(self.d/'performance','fixture',self.c)
    def run_tick(self,when=None):
        if when:self.c.value=when
        self.tick=p.Tick(self.d,self.c,self.nfl,self.k,lambda n:None,[1])
        return self.tick.execute()
    def test_tiers(self):
        self.assertEqual([p.cadence(t) for t in [-1,0,1,1800,1801,10800,10801,86400,86401,259200,259201,604800,604801]],[0,0,5,5,5,5,15,15,30,30,60,60,360])
    def test_due(self):
        a=self.run_tick()
        self.assertFalse(a['issues'],a)
        self.assertEqual(len(a['calls']),5)
        self.assertEqual(self.k.calls,4)
        self.assertEqual(len(next(iter(a['prices'].values()))['quotes']),2)
        self.assertFalse(self.run_tick()['calls'])
        self.assertEqual(self.engine.events(),[])
    def test_close(self):
        self.run_tick('2026-09-10T00:10:00Z')
        self.k.yes='0.55'
        self.run_tick('2026-09-10T00:15:00Z')
        self.k.yes='0.57'
        result=self.run_tick('2026-09-10T00:20:00Z')
        self.assertFalse(result['prices'])
        self.assertEqual(result['closed'][self.g['id']]['quote']['midpoint'],'0.565')
        self.assertFalse(self.run_tick('2026-09-10T00:25:00Z')['closed'])
    def test_gap(self):
        self.run_tick('2026-09-10T00:09:59Z')
        r=self.run_tick('2026-09-10T00:21:00Z')
        self.assertIsNone(r['closed'][self.g['id']]['quote'])
        self.assertTrue(r['issues'])
    def test_late(self):
        orig=self.k
        def late(route,args):
            if 'orderbook' in route:self.c.value='2026-09-10T00:20:00Z'
            return orig(route,args)
        self.k=late
        r=self.run_tick('2026-09-10T00:19:59Z')
        self.assertFalse(next(iter(r['prices'].values()))['quotes'])
        self.assertEqual(orig.calls,3)
    def test_no_rebaseline(self):
        self.engine.refresh(book(),'e.xlsx',2026,1,schedule_transport=self.nfl,market_transport=self.k)
        self.k.yes='0.10'
        self.run_tick('2026-09-09T19:00:00Z')
        self.g=game(True)
        result=self.run_tick(AFTER)
        self.assertEqual(len(result['changed']),1,result)
        report=self.engine.report(2026,1,AFTER)
        self.assertEqual(report['paired_games'],1)
        self.assertEqual(report['games'][0]['kalshi']['value'],'0.56')
        self.assertEqual(len([x for x in self.engine.events() if x['kind']=='market']),1)
        self.assertFalse(self.run_tick('2026-09-10T04:15:00Z')['calls'])
    def test_retry(self):
        self.k.fail=True
        r=self.run_tick()
        self.assertEqual(self.k.calls,6)
        self.assertTrue(r['issues'])
        self.assertFalse(self.tick.state['candidates'])
    def test_missing_date(self):
        self.g['time']=None
        self.assertFalse(self.run_tick()['prices'])
        self.assertEqual(self.k.calls,0)
    def test_ambiguous(self):
        self.k.extra.append(market('Seattle','XX'))
        self.run_tick('2026-09-10T00:16:00Z')
        self.assertFalse(self.tick.state['candidates'])
    def test_schedule_retry(self):
        self.nfl=lambda u:(503,b'')
        r=self.run_tick()
        self.assertEqual(len(r['calls']),2)
        self.assertEqual(self.k.calls,0)
        self.assertTrue(r['issues'])
    def test_result_frequency(self):
        self.run_tick('2026-09-10T02:49:00Z')
        a=self.run_tick('2026-09-10T02:50:00Z')
        self.assertEqual(a['calls'][0]['kind'],'results')
        self.assertFalse(self.run_tick('2026-09-10T03:00:00Z')['calls'])
        self.assertEqual(self.run_tick('2026-09-10T03:05:00Z')['calls'][0]['kind'],'results')
    def test_per_game_protocol(self):
        self.engine.observe_results(2026,1,self.nfl)
        self.engine.activate_game_cutoffs(2026,1,'fixture')
        self.engine.refresh(book(),'e.xlsx',2026,1,schedule_transport=self.nfl,market_transport=self.k)
        self.k.yes='0.12'
        self.run_tick('2026-09-10T00:15:00Z')
        self.g=game(True)
        run=self.run_tick(AFTER)
        path=self.d/'performance/reports'/(run['changed'][0][1]+'.json')
        report=self.engine.replay_report(path)
        self.assertEqual(report['games'][0]['kalshi']['value'],'0.56')
        self.assertEqual(report['paired_games'],1)
        self.assertEqual(run['closed'][self.g['id']]['quote']['midpoint'],'0.35')
    def test_corrected_score(self):
        self.engine.refresh(book(),'e.xlsx',2026,1,schedule_transport=self.nfl,market_transport=self.k)
        self.g=game(True)
        self.run_tick(AFTER)
        self.g=game(True,31)
        run=self.run_tick('2026-09-10T11:00:00Z')
        self.assertEqual(run['calls'][0]['kind'],'correction')
        report=self.engine.report(2026,1,self.c())
        self.assertEqual(report['games'][0]['outcome']['home_score'],31)
        self.assertFalse(self.run_tick('2026-09-10T11:05:00Z')['calls'])
    def test_changed_source(self):
        self.run_tick('2026-09-10T00:15:00Z')
        q=self.tick.state['candidates'][self.g['id']]
        (self.tick.run/f"call-{q['call']:03d}.body").write_bytes(b'{}')
        r=self.run_tick('2026-09-10T00:20:00Z')
        self.assertIsNone(r['closed'][self.g['id']]['quote'])
        self.assertIn('Closing benchmark',[a for a,b in r['issues']])
    def test_limit(self):
        self.k=lambda *args:(429,b'')
        r=self.run_tick()
        self.assertEqual(len(r['calls']),2)
        self.assertTrue(r['issues'])
    def test_lock(self):
        lock=self.d/'test.lock'
        lock.touch()
        from pe_recovery import Recovery
        with lock.open('r+b') as f, patch.object(p.Tick,'execute') as execute:
            p.fcntl.flock(f,p.fcntl.LOCK_EX)
            p.run(self.d,clock=self.c,nfl=self.nfl,kalshi=self.k,
                  recovery=Recovery(self.d,lock),preload=lambda:None)
            execute.assert_not_called()
            self.assertEqual(p.read(self.d/'periodic-v1/health.json')['state'],'Busy')
    def test_views(self):
        import nfl_periodic_view as view
        from collections import defaultdict
        self.run_tick('2026-09-10T00:15:00Z')
        p.update(self.tick.root/'health.json',dict(at=self.c(),state='OK',note='Check'))
        rows=defaultdict(list)
        view.ops(self.d,rows,0)
        self.assertEqual(rows['NFL prices'][0][1],2)
        self.assertEqual(rows['NFL discovery'][0][1],2)
        self.assertIn(b'NE at SEA',view.market_page(self.d,p.k.aware(self.c())))
        self.g=game(True)
        self.run_tick(AFTER)
        self.assertIn(b'27',view.market_page(self.d,p.k.aware(self.c())))
    def test_ingame_is_not_a_final(self):
        self.g=game(True)
        self.g['summary'].update(phase='INGAME',quarter='Q3')
        run=self.run_tick('2026-09-10T02:51:00Z')
        self.assertFalse(run['issues'])
        self.assertFalse(run['prices'])
        self.assertFalse(self.tick.state['weeks']['1']['games'][0]['final'])
        self.assertEqual(self.run_tick('2026-09-10T03:05:00Z')['calls'][0]['kind'],'results')
