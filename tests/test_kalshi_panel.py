import tempfile, unittest, json, sqlite3
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter
import kalshi_panel as k
import edge_health as h

NOW=1798243200
def request(sport='NFL',**kw):
    return dict(dict(sport=sport,queued=NOW-4,sent=NOW-3,kind='book',status=200,outcome='ok',retry=0),**kw)

class Panel(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db=self.root/'Kalshi/requests.sqlite'
        self.db.parent.mkdir()
        self.n=self.root/'NCAA-pilot-202612/archive'
        self.f=self.root/'periodic-v1/runs'
        self.k=self.root/'kalshi/run-1'
        for d in (self.n,self.f,self.k):d.mkdir(parents=True)
        self.when=datetime.fromtimestamp(NOW-2,timezone.utc)
        self.folder=self.when.strftime("%Y%m%dT%H%M%S")+'Z-x'
        self.iso=self.when.isoformat()
    def store(self,rows):
        db=sqlite3.connect(self.db)
        db.execute("CREATE TABLE calls(sport,queued,sent,kind,status,outcome,retry)")
        db.executemany("INSERT INTO calls VALUES(:sport,:queued,:sent,:kind,:status,:outcome,:retry)",rows)
        db.commit();db.close()
    def write(self,p,obj):
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(json.dumps(obj))
    def test_missing_db(self):
        self.assertIn("unavailable",k.build(self.root,self.root,NOW))
        self.assertFalse(self.db.exists())
    def test_count(self):
        rows=[request(),request(status=429,outcome='http_error'),request(retry=1),
              request(status=None,outcome='transport_error'),request(status=None,sent=None,outcome='cooldown'),
              request(status=None,sent=None,outcome='duplicate'),request(status=None,sent=None,outcome='waiting')]
        c=k.rollup(NOW-6,NOW,rows,[])['NFL']
        self.assertEqual((c['sent'],c['limited'],c['errors'],c['retry'],c['holds'],c['pending']),(4,1,1,1,2,1))
        self.assertIn('HTTP 429',k.incidents(rows))
    def test_window(self):
        self.store([request(),request('MLB'),request('NCAA',queued=NOW-86401,sent=NOW-86401)])
        initial=self.db.read_bytes()
        first,rows=k.traffic(self.db,NOW)
        self.assertEqual(len(rows),2)
        self.assertEqual(k.rollup(NOW-86400,NOW,rows,[])['NCAA']['sent'],0)
        self.assertEqual(k.rollup(first,NOW,rows,[])['NCAA']['sent'],1)
        self.assertEqual(initial,self.db.read_bytes())
    def test_coverage(self):
        self.store([request('NCAA'),request()])
        self.write(self.f/self.folder/'receipt.json',dict(start=self.iso,prices={'g':dict(game=dict(home='A',away='B'),quotes={'A':{}})},issues=[]))
        self.write(self.n/self.folder/'start.json',dict(started=self.iso))
        self.write(self.n/self.folder/'report.json',dict(games=[dict(book=x,candidate_home_yes=str(i)) for i,x in enumerate(['failed','failed','deferred','observed','unmatched','start_passed'])],issues=[dict(source='0',reason='ValueError: missing resting bids'),dict(source='1',reason='HTTP 503')]))
        self.write(self.k/'shared-discovery.json',dict(source='a',opened_at=self.iso,reused=2))
        self.write(self.k/'complete.json',{})
        self.write(self.k/'summary.json',dict(shared_requests=2,discovery_source='a'))
        a=k.rollup(NOW-10,NOW,[],k.schedule(self.root,self.root,NOW-10,NOW))
        self.assertEqual(a['NCAA'],Counter(runs=1,unmatched=1,thin=1,other=1,deferred=1,usable=1,flagged=1))
        self.assertEqual(a['NFL'],Counter(runs=1,usable=1,other=1,reused=2))
        text=k.build(self.root,self.root,NOW)
        for x in ['1 / 3 (33%)','1 / 2 (50%)','3</strong><span>Calls avoided','Partial history','MLB runs separately']:self.assertIn(x,text)
    def test_malformed(self):
        self.store([request()])
        self.write(self.f/self.folder/'receipt.json',{})
        self.assertIn("activity unavailable",k.build(self.root,self.root,NOW))
    def test_escape(self):
        self.assertNotIn('<script>',k.incidents([request(kind='<script>',outcome='transport_error')]))
    def test_health(self):
        import edge_ops
        key="NCAA Kalshi"
        ticker="KXNCAAMBGAME-TEST"
        receipts={k:dict(status=200) for k in ("markets-0",ticker)}
        r=dict(games=[dict(book="failed",candidate_home_yes=ticker)],counts=dict(failed=1),
               markets={ticker:{}},issues=[dict(source=ticker,reason="ValueError: missing resting bids")],finished=self.iso)
        for code,expected in [(200,"Limited"),(502,"Attention")]:
            receipts[ticker]["status"]=code
            status=edge_ops.ncaa_market_state(r,receipts)
            state=h.facts({key:[(NOW,2,status,"")]},[],NOW,{key:("hourly",4800)})["rows"][key]
            self.assertEqual(h.check(key,*state,NOW)[0],expected)
