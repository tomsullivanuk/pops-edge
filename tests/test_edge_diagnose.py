import unittest,json,tempfile,subprocess,copy
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
import edge_diagnose as e
import edge_health as h

class Cases(unittest.TestCase):
 def setUp(self):
    tmp=tempfile.TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root=Path(tmp.name)
    self.sent=[]
    self.day='2026-12-25'
    self.folder=self.root/'attempts'/self.day
    self.folder.mkdir(parents=True)
    (self.root/'health').mkdir()
    self.c=dict(day=self.day,started='2026-12-25T14:00:03+00:00',finished='2026-12-25T14:01:31+00:00',
        status='needs_review',reason='day_unavailable',pages=[],
        available_dates=[f'2026-12-{d}' for d in range(27,31)])
    self.c['future']={d:dict(error='TimeoutError') for d in self.c['available_dates']}
    self.h=dict(checked='2026-12-25T14:50:23-06:00',state='REVIEW',
        note='No games on the ESPN schedule at capture time. Future forecast coverage incomplete or unverified.')
    self.now=e.stamp(self.h['checked'])+5
    self.rows={'COOPER':['Attention','needs_review',e.stamp(self.c['started'])],
        'COOPER health':['Attention','REVIEW',e.stamp(self.h['checked'])],
        'COOPER import':['Healthy','OK',self.now]}
    self.save()
 def save(self):
    (self.folder/'result.json').write_text(json.dumps(self.c))
    (self.root/'health/latest.json').write_text(json.dumps(self.h))
 def go(self,prev=None,send=None):
    self.now+=300
    d=h.advance(prev or {},self.rows,self.now)
    e.process(d,prev or {},self.root,h.ADVICE,send or (lambda *args:self.sent.append(args)),notice=lambda send,*args:send(*args),periodic=self.root)
    return json.loads(json.dumps(d))
 def test_pair(self):
    d=self.go()
    self.assertEqual(len(d['active']),2)
    self.assertEqual(len(d['diagnoses']),1)
    self.assertIn('4 of 4',self.sent[0][1])
    self.assertIn('Dec 30',self.sent[0][1])
    self.assertEqual(len(self.go(d)['alerts']),1)
    self.assertEqual(len(self.sent),1)
    (self.root/'status.json').write_text(json.dumps(d))
    with patch('edge_health.time.time',return_value=self.now):
        page=h.panel(self.root)
        self.assertIn('1 open · 2 flagged checks',page)
        self.assertIn('Dispatched',page)
 def test_changed_impact(self):
    d=self.go()
    self.c['future']['2026-12-30']={'games':1}
    self.save()
    self.go(d)
    self.assertIn('3 of 4',self.sent[1][1])
 def test_stale(self):
    self.now+=1300
    self.assertEqual(len(self.go()['diagnoses']),2)
 def test_unrelated(self):
    self.c['reason']='other'
    self.save()
    self.assertEqual(len(self.go()['diagnoses']),2)
 def test_malformed(self):
    (self.folder/'result.json').write_text('{')
    d=self.go()
    self.assertEqual(len(d['diagnoses']),2)
    self.assertFalse(self.sent)
    self.go(d)
    self.assertEqual(len(self.sent),1)
 def test_outage(self):
    d=self.go()
    orig=self.rows
    self.rows={'Reader':['Attention','Unavailable',self.now]}
    d=self.go(d)
    self.assertEqual(self.sent[-1][0],'Reader')
    self.rows=orig
    self.go(d)
    self.assertEqual(len(self.sent),2)
 def test_dispatch_failure(self):
    def fail(*args):raise subprocess.TimeoutExpired('osascript',8)
    d=self.go(send=fail)
    self.assertEqual(d['alerts'][0]['state'],'Dispatch failed')
    self.assertTrue(self.go(d)['dispatched'])
 def test_no_quotes(self):
    self.rows={'NCAA Kalshi':['Limited','Missing resting bids',self.now]}
    self.go(self.go())
    self.assertFalse(self.sent)
 def test_recurrence(self):
    self.rows={'ESPN':['Attention','Review',self.now]}
    d=self.go(self.go())
    self.rows={'ESPN':['Healthy','OK',self.now]}
    d=self.go(d)
    self.rows={'ESPN':['Attention','Review',self.now]}
    d=self.go(self.go(d))
    self.assertEqual(len(self.sent),2)
    self.assertEqual(len(d['history']),1)
 def test_season(self):
    t=datetime(2027,2,14,tzinfo=h.CT).timestamp()
    self.assertEqual(h.check('NFL collector',t,'Failed',660,t)[0],'Attention')
 def test_nfl_gap(self):
    p=self.root/'runs/20261225T210003Z/receipt.json'
    p.parent.mkdir(parents=True)
    end='2026-12-25T21:00:05+00:00'
    src=e.stamp(end)
    (self.root/'health.json').write_text(json.dumps(dict(at=end,state='Review')))
    d=dict(start='2026-12-25T21:00:03+00:00',end=end,issues=[['Collector','Gap since 2026-12-25T20:50:04+00:00']])
    p.write_text(json.dumps(d))
    self.assertIn('10.0 minutes',e.nfl_gap(self.root,src)[0])
    self.assertIsNone(e.nfl_gap(self.root,src-60))
    d['issues'].append(['Kalshi','transport failure'])
    p.write_text(json.dumps(d))
    self.assertIsNone(e.nfl_gap(self.root,src))
 def test_catalog(self):
    import hashlib
    p=self.root/'NCAA-pilot-202612/archive/20261225T210504Z-test'
    p.mkdir(parents=True)
    start='2026-12-25T21:05:04+00:00'
    (p/'start.json').write_text(json.dumps(dict(started=start)))
    (p/'report.json').write_text(json.dumps(dict(issues=[dict(source='catalog',reason='ValueError: unexpected or duplicate ticker')],games=[{}],counts=dict(source_incomplete=1))))
    t=e.stamp(start)
    for suffix,expected in [('BCD',True),('A-B',False)]:
        event='KXNCAAMBGAME-26DEC29A-BCD'
        raw=json.dumps(dict(markets=[dict(ticker=event+'-'+team,event_ticker=event) for team in ['A-B',suffix]])).encode()
        (p/'markets-0.raw').write_bytes(raw)
        (p/'markets-0.json').write_text(json.dumps(dict(status=200,sha256=hashlib.sha256(raw).hexdigest())))
        self.assertEqual(bool(e.catalog(self.root,t)),expected)
        self.assertIsNone(e.catalog(self.root,t+1))
        (p/'markets-0.raw').write_bytes(raw+b' ')
        self.assertIsNone(e.catalog(self.root,t))
