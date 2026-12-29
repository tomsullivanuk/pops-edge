import datetime as dt,tempfile,unittest
from pathlib import Path
from unittest.mock import patch,Mock
import cooper_retry as cr,cooper_capture as c,cooper_recovery as r,pe_recovery as pe
class Cases(unittest.TestCase):
 def setUp(self):
    tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
    self.root=root=Path(tmp.name)/'COOPER';self.day='2026-12-29'
    self.now=dt.datetime(2026,12,29,8,25,tzinfo=c.CT)
    self.base=root/'attempts'/self.day
    self.base.mkdir(parents=True)
    self.inbox=root/'inbox';self.inbox.mkdir()
    (root/'enabled').touch();(root/'browser-recovery').write_bytes(b'1')
    self.journal=root.parent/'recovery-3a';self.journal.mkdir();(self.journal/'enabled').write_bytes(b'1')
    self.d=dict(day=self.day,status='needs_review',reason='TimeoutError',retry=0,pages=[{}],
               finished=(self.now-dt.timedelta(minutes=15)).isoformat(),diagnostic=dict(reason='TimeoutError',stage='page_range',outcome='failed'))
    c.record(self.base/'result.json',self.d)
    now=self.now
    class Clock(dt.datetime):
        @classmethod
        def now(cls,tz=None):return now
    self.recovery=pe.Recovery(self.journal,root/'writer')
    self.capture=Mock()
    clock=patch.object(dt,'datetime',Clock)
    clock.start()
    self.addCleanup(clock.stop)
 def check(self):return r.daily_check(self.root,self.inbox,self.now,capture=self.capture,recovery=self.recovery)[0]
 def test_pause(self):
    (self.journal/'enabled').write_bytes(b'0')
    self.assertEqual(self.check(),'FAILED');self.capture.assert_not_called()
 def test_window(self):
    self.now=self.now.replace(hour=9)
    self.assertEqual(self.check(),'FAILED');self.capture.assert_not_called()
 def test_import_exists(self):
    (self.inbox/(self.day+'-manual')).mkdir();self.assertEqual(self.check(),'FAILED');self.capture.assert_not_called()
 def test_wait(self):
    self.now=self.now.replace(minute=15)
    self.assertEqual(self.check(),'RETRYING');self.capture.assert_not_called()
 def test_no_collision(self):
    (self.base/'retry1').mkdir()
    self.assertEqual(self.check(),'PENDING');self.capture.assert_not_called()
 def test_limits(self):
    def run(mode,retry,expected_day):
        dest=self.base/f'retry{retry}';dest.mkdir()
        c.record(dest/'result.json',dict(self.d,retry=retry))
        raise SystemExit
    self.capture.side_effect=run
    self.assertEqual(self.check(),'FAILED')
    self.assertEqual(self.check(),'FAILED')
    self.assertEqual(self.capture.call_count,2)
    self.assertEqual(cr.read(self.base/'result.json'),self.d)
    with self.recovery.db() as db:self.assertEqual(db.execute("select count(*) from log where result='Failed'").fetchone()[0],2)
 def test_reasons(self):
    for stage in ('first_row','page_range','next_page','snapshot_validation','navigation','select_date'):
        self.d['diagnostic']['stage']=stage
        self.assertEqual(bool(cr.retry_kind(self.d,self.root,self.now)),stage in ('first_row','page_range','next_page'))
    self.d['reason']='probability_total';self.assertFalse(cr.retry_kind(self.d,self.root,self.now))

 def test_future_only(self):
    d=dict(self.d,status='saved_locally',available_dates=[self.day,'2026-12-30','2026-12-31'],
           future={'2026-12-30':dict(error='TimeoutError',diagnostic=self.d['diagnostic']),
                   '2026-12-31':dict(error='probability_total')})
    retry=Mock(return_value=False)
    cr.advances(self.root,self.base,self.base,d,self.now,retry=retry)
    retry.assert_called_once()
    self.assertEqual(retry.call_args.args[3],{'2026-12-30'})

 def test_unverified_delivery(self):
    d=dict(self.d,reason='inbox_unavailable',games=1)
    c.record(self.base/'result.json',d)
    with self.assertRaises((ValueError,KeyError)):
        self.check()
    self.assertEqual(list(self.inbox.iterdir()),[])

 def test_repeat_notice(self):
    send=Mock()
    for _ in range(2):
        r.announce(self.root,self.day,'FAILED','missing',send)
    send.assert_called_once()

 def test_delivery_preserves_failed_receipt(self):
    name='COOPER-'+self.day+'-01.mhtml'
    blob=b'synthetic'
    (self.base/name).write_bytes(blob)
    page=dict(file=name,rows=1,positions='1-1',terminal=True,selected_date=self.day,sha256=cr.sha(blob))
    source=self.base/'result.json'
    c.record(source,dict(self.d,reason='inbox_unavailable',games=1,pages=[page]))
    original=source.read_bytes()
    self.assertEqual(self.check(),'SAVED')
    self.assertEqual(self.check(),'SAVED')
    event=cr.read(self.base/'delivery-result.json')
    self.assertEqual(event['original_digest'],cr.sha(original))
    self.assertEqual(source.read_bytes(),original)
    self.assertEqual(len(list(self.inbox.iterdir())),1)
    self.capture.assert_not_called()

 def test_after_cutoff_no_actions(self):
    capture=Mock()
    advance=Mock()
    state,note=r.check(self.root,self.inbox,self.now.replace(hour=9),
                       capture=capture,recovery=self.recovery,advance=advance)
    self.assertEqual(state,'FAILED')
    capture.assert_not_called()
    advance.assert_not_called()
