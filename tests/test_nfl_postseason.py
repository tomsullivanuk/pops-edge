from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
import json
import nfl_periodic as p
import nfl_postseason as post
from nfl_periodic_view import market_page
from tests.test_nfl_performance import Clock,Transport,game,market
from tests.test_nfl_game_cutoffs import schedule_page

class Playoffs(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        self.c=Clock()
        self.c.value='2027-02-14T23:25:00Z'
        self.book=Transport()
        self.g=game()
        self.g.update(seasonType='POST',weekType='SB',week=4,time='2027-02-14T23:30:00Z')
        self.event=dict(event=dict(series_ticker='KXSB',event_ticker='KXSB-27',mutually_exclusive=True),
            markets=[dict(yes_sub_title=name,ticker='KXSB-27-'+team,event_ticker='KXSB-27',status='active',
                market_type='binary',rules_primary=f'If {name} wins the 2027 Pro Football Championship, then the market resolves to Yes.')
                for team,name in [('SEA','Seattle'),('NE','New England')]])
    def page(self):
        return schedule_page([self.g],4).replace(b'REG',b'POST')
    def fetch(self,route,params):
        if route.startswith('/events/'):
            self.assertEqual(route,'/events/KXSB-27')
            return 200,json.dumps(self.event).encode()
        return self.book(route,params)
    def run_tick(self,at=None):
        if at:self.c.value=at
        self.tick=p.Tick(self.d,self.c,lambda url:(200,self.page()),self.fetch,lambda x:None)
        with patch.dict(post.ROUNDS,{'SB':post.ROUNDS['SB']},clear=True):
            return self.tick.execute()
    def test_full_cycle(self):
        a=self.run_tick()
        self.assertFalse(a['issues'],a['issues'])
        self.assertEqual(len(a['prices'][self.g['id']]['quotes']),2)
        self.assertFalse(self.run_tick()['calls'])
        close=self.run_tick('2027-02-14T23:30:00Z')
        self.assertFalse(close['prices'])
        self.assertEqual(close['closed'][self.g['id']]['quote']['ticker'],'KXSB-27-SEA')
        self.g['summary']=game(True)['summary']
        self.g['summary']['startTime']=self.g['time']
        r=self.run_tick('2027-02-15T03:00:00Z')
        self.assertEqual(r['calls'][0]['kind'],'results')
        self.assertFalse(r['changed'])
        self.assertFalse((self.d/'performance').exists())
        html=market_page(self.d,p.k.aware(self.c())).decode()
        for x in ('Title','Super Bowl LXI','27–7'):self.assertIn(x,html)
        self.g['summary']['homeTeam']['score']['total']=10
        self.assertEqual(self.run_tick('2027-02-15T13:00:00Z')['calls'][0]['kind'],'correction')
        self.assertIn('27–10',market_page(self.d,p.k.aware(self.c())).decode())
    def test_missing_team(self):
        self.g['homeTeam']=None
        self.assertFalse(self.run_tick()['prices'])
        self.assertFalse(self.book.calls)
    def test_bad_contract(self):
        self.event['markets'][0]['ticker']='KXSB-27-CHI'
        self.assertTrue(self.run_tick()['issues'])
        self.assertFalse(self.tick.state['candidates'])
    def test_bad_round(self):
        self.g['weekType']='WC'
        self.assertTrue(self.run_tick()['issues'])
        self.assertFalse(self.run_tick()['calls'])
    def test_duplicate(self):
        self.event['markets']*=2
        self.assertTrue(self.run_tick()['issues'])
        self.assertFalse(self.tick.state['candidates'])
    def test_activation(self):
        self.assertEqual(sum(x[1] for x in post.ROUNDS.values()),13)
        self.assertEqual(p.END.isoformat(),'2027-02-22T00:00:00-06:00')
        t=p.Tick(self.d,self.c,lambda u:(200,self.page()),self.fetch)
        t.at=p.k.aware('2027-01-09T05:59:00Z')
        self.assertEqual(post.collect(t,p.schedule_due),[])
    def test_no_post_kickoff(self):
        self.assertFalse(self.run_tick('2027-02-14T23:31:00Z')['prices'])
        self.assertFalse(self.book.calls)
    def test_prefer_game_contracts(self):
        self.book.extra=json.loads(json.dumps([market(),market('New England','NE')])
                .replace('26SEP09','27FEB14').replace('Sep 9, 2026','Feb 14, 2027'))
        r=self.run_tick()
        self.assertFalse(r['issues'],r['issues'])
        quotes=r['prices'][self.g['id']]['quotes']
        self.assertEqual(len(quotes),2)
        self.assertTrue(all(q['ticker'].startswith('KXNFLGAME-') for q in quotes.values()))
        self.assertFalse(any(c['request'][0].startswith('/events') for c in r['calls']))
    def test_round_isolation(self):
        for code,(week,count,label,slug,start,expected) in post.ROUNDS.items():
            g=game()
            g.update(week=week,weekType=code,seasonType='POST',time=expected+'T20:00:00Z')
            if code!='SB':g['awayTeam']['fullName']='Chicago Bears'
            raw=schedule_page([g],week).replace(b'REG',b'POST')
            self.assertEqual(post.parse(raw,2026,code)[0]['week'],label)
            with self.assertRaises(ValueError):post.parse(schedule_page([g],week),2026,code)
    def test_receipt_tampering(self):
        self.run_tick()
        (self.tick.run/'call-000.body').write_bytes(b'{}')
        r=self.run_tick('2027-02-14T23:26:00Z')
        self.assertTrue(r['issues'])
        self.assertFalse(r['prices'])
    def test_late_title_book(self):
        old=self.fetch
        def late(route,params):
            if route.endswith('/orderbook'):self.c.value=self.g['time']
            return old(route,params)
        self.fetch=late
        self.assertTrue(self.run_tick()['issues'])
        self.assertFalse(self.tick.state['candidates'])
