import unittest,tempfile,json,time,hashlib,re
from pathlib import Path
from unittest.mock import patch
import edge_health as h
T=1798200000
def page(values,at=T,issues=()):
    rows={k:[v] for k,v in values.items()}
    return '<h1>Operations</h1>'+h.section(rows,issues,at,{k:('',180) for k in rows})
class Health(unittest.TestCase):
    def test_unreachable(self):
        self.assertEqual(list(h.observe(lambda:'',T)),['Reader'])
    def test_stale_snapshot(self):
        self.assertEqual(h.observe(lambda:page({'ESPN':(T,1,'OK','')},T-361),T)['Snapshot'][0],'Unknown')
    def test_source(self):
        d=h.observe(lambda:page({'ESPN':(T,1,'OK',''),'NCAA Kalshi':(T,2,'Review','request failure')}),T)
        self.assertEqual((d['ESPN'][0],d['NCAA Kalshi'][0]),('Healthy','Attention'))
    def test_corrupt(self):
        d=h.observe(lambda:page({'ESPN':(T,1,'OK',''),'COOPER':(T,0,'SAVED','')},T,['NCAA · incomplete records']),T)
        self.assertEqual((d['ESPN'][0],d['COOPER'][0]),('Unknown','Healthy'))
    def test_status(self):
        for k,s,age,limit,expect in [('ELWAY inbox','Watching',60,180,'Healthy'),('ELWAY inbox','Watching',200,180,'Attention'),('COOPER','NO GAMES',20,200,'Healthy'),('MLB prices','no-due-work',20,600,'Healthy'),('NFL refresh','Interrupted',10,0,'Attention'),('NFL results','Absent',T,0,'Waiting'),('ESPN','OK',-1,100,'Unknown'),('NFL prices','what',5,0,'Unknown')]:
            self.assertEqual(h.check(k,T-age,s,limit,T)[0],expect)
        self.assertEqual(h.check('NFL collector',T,'OK',660,T+86400*65)[0],'Waiting')
    def test_no_false_recovery(self):
        d=h.advance({}, {'COOPER':['Attention','Failed',T]},T)
        for state in ['Waiting','Unknown','Healthy']:
            d=h.advance(d,{'COOPER':[state,'status',T],'COOPER import':['Healthy','OK',T+1]},T+1)
            self.assertIn('COOPER',d['active'])
        d=h.advance(d,{'Reader':['Attention','Unavailable',T+2]},T+2)
        self.assertEqual(len(d['active']),2)
    def test_disk(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            self.assertIn('unavailable',h.panel(p))
            a=h.run(p,lambda:'')
            b=h.run(p,lambda:'')
            self.assertEqual(a['active']['Reader']['start'],b['active']['Reader']['start']); self.assertEqual(len(b['active']),1)
            c=h.run(p,lambda:page({'ELWAY inbox':(time.time(),0,'Watching','secret')},time.time()))
            self.assertFalse(c['active'])
            self.assertEqual(len(c['history']),1)
            self.assertNotIn('secret',str(c))
            self.assertIn('No open',h.panel(p))
            with patch('edge_health.time.time',return_value=time.time()+700):
                self.assertIn('overdue',h.panel(p))
            self.assertIn('Reader',h.run(p,lambda:'')['active'])
            (p/'status.json').write_text('{')
            self.assertIn('unavailable',h.panel(p))
            with self.assertRaises(ValueError):h.run(p,lambda:'')
    def test_capture_vocabulary(self):
        for state,expected in [('saved_locally','Healthy'),('incomplete','Attention'),('review_unconfirmed','Attention')]:
            result=h.observe(lambda:page({'COOPER':(T,0,state,''),'COOPER health':(T,0,'REVIEW','')}),T)
            self.assertEqual(result['COOPER'][0],expected)
            self.assertEqual(result['COOPER health'][0],'Attention')
        for state in ('RETRYING','PREDICTIONS PENDING'):
            self.assertEqual(h.check('COOPER health',T,state,1200,T)[0],'Waiting')
