"""No live sends, Keychain access or changes to existing jobs."""
import sys, tempfile, unittest, json
from unittest.mock import Mock
from pathlib import Path

import heartbeat as h

T=1800000000
class Tests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.s=h.initial()
        self.s["paired"]=True
        self.sender=Mock(return_value="accepted")
        self.state=self.root/"local.json"
        self.publish(T)

    def publish(self,t):
        for key,(file,age) in h.SOURCES.items():
            p=self.root/file
            p.parent.mkdir(exist_ok=True)
            data=dict(checked=t-10,sequence=1,rows={"Reader":["Healthy"]},active={},
                      mode="active",version=1,irrelevant="PRIVATE")
            p.write_text(json.dumps(data))

    def change(self,key,**kw):
        p=self.root/h.SOURCES[key][0]
        data=json.loads(p.read_text())
        data.update(**kw)
        p.write_text(json.dumps(data))

    def step(self,t=T):
        h.tick(self.s,self.root,t,self.sender,lambda s:h.save(s,self.state))
        self.s=h.load(self.state)

    def test_no_configuration(self):
        self.s=h.initial()
        self.step()
        self.sender.assert_not_called()

    def test_success_and_privacy(self):
        self.step()
        self.sender.assert_called_once_with("tick")
        self.assertEqual(self.s["accepted"],T)
        self.assertNotIn("PRIVATE",self.state.read_text())
        self.assertEqual(self.state.stat().st_mode & 0o777,0o600)

    def test_three_advancing(self):
        for offset in (0,300,600,900):
            self.publish(T+offset)
            self.step(T+offset)
        self.assertEqual(self.s["successes"],4)

    def test_no_replay_after_restart(self):
        self.step()
        self.publish(T+300)
        self.change("Operations",checked=T-10)
        self.step(T+300)
        self.assertEqual(self.sender.call_count,1)
        self.assertIn("Waiting",self.s["reason"])

    def test_no_backfill(self):
        self.step()
        self.publish(T+3600)
        self.step(T+3600)
        self.assertEqual(self.sender.call_count,2)

    def test_bad_clocks(self):
        for key in h.SOURCES:
            for t in [T+1,T-1000,"now",None,float("nan"),True]:
                self.publish(T)
                self.change(key,checked=t)
                self.assertFalse(h.samples(self.root,T)[0])

    def test_invalid_file(self):
        for key,(file,age) in h.SOURCES.items():
            p=self.root/file
            p.write_text("{")
            self.step()
            self.assertIn(key,self.s["reason"])
            p.unlink()
            self.step()
            self.assertIn(key,self.s["reason"])
            self.publish(T)
        self.sender.assert_not_called()

    def test_symlink(self):
        p=self.root/h.SOURCES["Phone monitor"][0]
        p.rename(self.root/"moved")
        p.symlink_to(self.root/"moved")
        self.step()
        self.sender.assert_not_called()

    def test_bad_structure(self):
        self.change("Operations",rows={})
        self.step()
        self.sender.assert_not_called()

    def test_paused_by_operator(self):
        self.change("Phone monitor",mode="paused")
        self.step()
        self.assertEqual(self.sender.call_count,1)

    def test_rejected_phone_configuration(self):
        self.change("Phone monitor",mode="rejected")
        self.step()
        self.sender.assert_not_called()

    def test_incident_not_monitor_failure(self):
        self.change("Operations",active={"COOPER":{},"MLB results":{}},rows={"Reader":["Attention"]})
        self.step()
        self.sender.assert_called_once_with("tick")
        self.assertNotIn("MLB",self.state.read_text())

    def test_throttle(self):
        self.step()
        self.publish(T+120)
        self.step(T+120)
        self.assertEqual(self.sender.call_count,1)

    def test_rate_limit(self):
        self.sender.return_value="limited"
        self.step()
        self.step(T+60)
        self.assertEqual(self.sender.call_count,1)
        self.assertEqual(self.s["accepted"],0)

    def test_no_false_success(self):
        for error in ["keychain","temporary","rejected","unconfirmed","invalid","PRIVATE"]:
            self.s=h.initial()
            self.s["paired"]=True
            self.sender.return_value=error
            self.step()
            self.assertFalse(self.s["accepted"])
            self.assertFalse(self.s["sent"])
            self.assertNotIn("PRIVATE",self.state.read_text())

    def test_transient(self):
        self.sender.side_effect=["temporary","accepted"]
        self.step()
        self.step(T+30)
        self.step(T+60)
        self.assertEqual(self.s["successes"],1)
        self.assertEqual(self.s["attempts"],2)

    def test_no_success_on_crash(self):
        self.sender.side_effect=RuntimeError()
        with self.assertRaises(RuntimeError):self.step()
        self.assertEqual(h.load(self.state)["accepted"],0)

    def test_drill_and_recovery(self):
        self.step()
        self.s["hold_until"]=T+1080
        for n in range(30,1080,30):
            self.publish(T+n)
            self.step(T+n)
        self.assertEqual(self.sender.call_count,1)
        self.step(T+1080)
        self.assertEqual(self.s["successes"],2)
        self.assertEqual(self.s["accepted"],T+1080)

    def test_backward_clock(self):
        self.step()
        self.step(T-550)
        self.assertEqual(self.sender.call_count,1)
        self.assertEqual(self.s["checked"],T)
