import unittest,tempfile,json,ssl,time,fcntl
from unittest.mock import Mock,patch
from pathlib import Path
from datetime import datetime,timezone,timedelta
from pe_recovery import Recovery
from recovery_watch import Watchdog

class Checks(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory();self.addCleanup(d.cleanup)
        root=Path(d.name)
        self.r=Recovery(root,root/'writer')
        self.w=Watchdog(self.r,root,Mock(),Mock(),Mock())
        pause=patch.object(time,'sleep')
        pause.start()
        self.addCleanup(pause.stop)
        self.r.writer.touch();(root/'monitor.lock').touch()
        self.r.switch(dict(enabled=True))
        with self.r.db():pass
        self.now=datetime.now(timezone.utc)
    def rows(self):
        with self.r.db() as db:return db.execute('SELECT * FROM log').fetchall()
    def test_control(self):
        for bad in [None,{},dict(enabled=1),dict(enabled='0'),dict(enabled=True,job='MLB')]:
            with self.assertRaises(ValueError):self.r.switch(bad)
        self.assertIn('Pause recovery',self.r.panel('token'))
        self.r.switch(dict(enabled=False));self.w.main()
        self.assertIn('Resume recovery',self.r.panel('token'))
        self.assertIsNone(self.r.reserve('Reader restart','test'))
        self.w.kick.assert_not_called()
    def test_limits(self):
        self.assertFalse(self.r.reserve('MLB','x'))
        for i in range(3):
            t=self.r.reserve('NFL public read','<bad>');self.assertTrue(t)
            self.assertFalse(self.r.reserve('NFL public read','x'))
            self.r.finish(t,'Failed')
        self.assertFalse(self.r.reserve('NFL public read','x'))
        self.assertIn('&lt;bad&gt;',self.r.panel('token'))
        self.w.alerts();self.w.alerts();self.w.notify.assert_called_once()
    def test_repeat(self):
        for i in range(5):self.r.finish(self.r.reserve('ESPN schedule','a'),'HTTP 200')
        self.w.alerts();self.w.notify.assert_called_once()
    def test_lock(self):
        with self.r.writer.open() as first,self.r.writer.open() as second:
            fcntl.flock(first,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):self.r.acquire(second,'NFL writer',time.time())
            self.assertFalse(self.rows())
            with self.assertRaises(BlockingIOError):self.r.acquire(second,'NFL writer')
            self.assertEqual(len(self.rows()),3)
            with self.assertRaises(BlockingIOError):fcntl.flock(second,fcntl.LOCK_EX|fcntl.LOCK_NB)
            time.sleep.side_effect=lambda _:first.close()
            self.assertTrue(self.r.acquire(second,'NCAA writer'))
    def test_cache(self):
        get=Mock(side_effect=[ValueError(),None,ValueError()])
        self.r.warm(get)
        with self.assertRaises(ValueError):self.r.warm(get)
        self.assertEqual(self.rows()[0]['result'],'Validated')
    def test_notice(self):
        sender=Mock(side_effect=[OSError(),OSError(),None]);self.r.notice(sender,'a','b')
        self.assertEqual(sender.call_count,3)
    def test_reader(self):
        with patch.object(self.w,'observed',return_value=time.time()),patch.object(self.w,'fresh',return_value=True):
            self.w.fetch.side_effect=TimeoutError()
            with self.r.writer.open() as h:
                fcntl.flock(h,fcntl.LOCK_EX);self.w.check();self.w.kick.assert_not_called()
            self.w.check();self.w.check();self.w.kick.assert_called_once_with('saved-reader',True)
            self.assertEqual(self.rows()[0]['result'],'Responding')
    def test_flap(self):
        with patch.object(self.w,'observed',return_value=time.time()):
            self.w.fetch.side_effect=[TimeoutError(),TimeoutError(),'up'];self.w.check();self.w.kick.assert_not_called()
    def test_monitor(self):
        with patch.object(self.w,'observed',side_effect=[0,0,time.time(),time.time()]):
            self.w.check();self.w.kick.assert_called_once_with('operations.health')
            self.assertEqual(self.rows()[0]['result'],'Fresh check')

    def test_unknown_response_is_not_restart_authority(self):
        self.w.fetch.side_effect=ValueError('bad response')
        with patch.object(self.w,'observed',return_value=time.time()):
            self.w.check()
        self.w.kick.assert_not_called()

    def test_age_running_ticket(self):
        with patch.object(time,'time',return_value=10000):
            ticket=self.r.reserve('ESPN schedule','test')
        with patch.object(time,'time',return_value=10601):
            self.assertTrue(self.r.reserve('ESPN schedule','test'))
        self.r.finish(ticket,'Validated')
        self.assertEqual(self.rows()[0]['result'],'Unverified')
