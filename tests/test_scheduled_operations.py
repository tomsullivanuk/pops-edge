import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from pe_recovery import Recovery
import scheduled_operations as jobs


class Schedule(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.archive=self.root/'archive'
        self.recovery=Recovery(self.root,self.root/'writer')
        self.transport=Mock()

    def run_at(self,clock):
        return jobs.ncaa_tick(self.archive,b'',clock=clock,recovery=self.recovery,
                              transport=self.transport,pause=lambda n:None)

    def test_before_after_and_lock_delay(self):
        for instant in (jobs.START-timedelta(seconds=1),jobs.END):
            with self.assertRaises(ValueError):
                self.run_at(lambda:instant)
        self.assertFalse(self.archive.exists())
        with self.assertRaises(ValueError):
            self.run_at(Mock(side_effect=[jobs.START,jobs.END]))
        self.transport.assert_not_called()

    def test_mid_run_cutoff(self):
        def collect(root,fetch,**kwargs):
            fetch('fixture')
        with patch.object(jobs.ncaa_collect,'collect',collect), self.assertRaises(ValueError):
            self.run_at(Mock(side_effect=[jobs.START,jobs.START,jobs.END]))
        self.transport.assert_not_called()

    def test_registry_season(self):
        self.assertIsNone(jobs.registry_check(self.root,jobs.END))
        with self.assertRaises(ValueError):
            jobs.registry_check(self.root,jobs.START)
        self.archive.mkdir()
        (self.archive/'.lock').touch()
        with patch.object(jobs.ncaa_maintenance,'inspect',return_value={'pending':[]}):
            jobs.registry_check(self.root,jobs.REGISTRY_START)
        self.assertEqual(json.loads((self.root/'maintenance/latest.json').read_bytes()),{'pending':[]})
        self.assertFalse((self.root/'collector').exists())

    def test_observer_lock_and_unpaired(self):
        import fcntl
        for job, name in [(jobs.heartbeat_tick,'pulse'),(jobs.phone_tick,'agent')]:
            state=self.root/name
            state.mkdir()
            send=Mock()
            with (state/(name+'.lock')).open('a') as f:
                fcntl.flock(f,fcntl.LOCK_EX)
                job(self.root,state,clock=lambda:1800000000,send=send)
            self.assertFalse((state/'state.json').exists())
            job(self.root,state,clock=lambda:1800000000,send=send)
            self.assertEqual(json.loads((state/'state.json').read_bytes())['checked'],1800000000)
            send.assert_not_called()

    def test_shadow_cutoff(self):
        from datetime import datetime
        run=Mock()
        jobs.shadow_tick(datetime(2027,1,11,20,37,tzinfo=jobs.CT),run)
        jobs.shadow_tick(datetime(2027,1,12,0,0,tzinfo=jobs.CT),run)
        run.assert_called_once()

    def test_market_paths(self):
        from nfl_postseason import route_market
        regular,championship=Mock(),Mock()
        for path in ('/events/KXSB-27','/markets/KXNFLAFCCHAMP-27-NE/orderbook',
                     '/events/KXSB-28','/events/other'):
            route_market(path,{},regular=regular,championship=championship)
        self.assertEqual(championship.call_count,2)
        self.assertEqual(regular.call_count,2)

    def test_shadow_page_guard(self):
        import elway_shadow as shadow
        page=Mock(url='https://example.invalid')
        with self.assertRaises(ValueError):
            shadow.select_table(page,Mock())
        page.url=shadow.URL
        page.frames=[]
        with self.assertRaisesRegex(ValueError,'ambiguous'):
            shadow.select_table(page,Mock())
        page.goto.assert_not_called()

    def test_reader_and_collector_schedule_contract(self):
        path=Path(__file__).resolve().parents[1]/'operations'/'installed-schedules.json'
        jobs=json.loads(path.read_bytes())
        self.assertEqual(len(jobs),14)
        self.assertEqual(jobs['cooper.capture']['StartCalendarInterval'],{'Hour':8,'Minute':0})
        self.assertNotIn('StartInterval',jobs['cooper.capture'])
        self.assertEqual(jobs['cooper.health']['StartInterval'],600)
        self.assertEqual(jobs['cooper.health']['StartCalendarInterval'],{'Hour':8,'Minute':30})
        self.assertEqual(jobs['ncaa.pilot']['StartCalendarInterval'],{'Minute':5})
        self.assertEqual([k['Minute'] for k in jobs['nfl.periodic']['StartCalendarInterval']],list(range(0,60,5)))
        self.assertEqual(jobs['operations.health']['StartInterval'],300)
        self.assertEqual(jobs['heartbeat']['StartInterval'],30)
        self.assertEqual(jobs['phone-alerts']['StartInterval'],60)
        self.assertEqual(jobs['recovery.watch']['StartInterval'],120)

    def test_end_after_writer_wait(self):
        import nfl_periodic as nfl
        self.recovery.writer.touch()
        now=Mock(side_effect=[(nfl.END-timedelta(seconds=1)).isoformat(),nfl.END.isoformat()])
        with patch.object(self.recovery,'acquire',return_value=True):
            nfl.run(self.root,clock=now,nfl=self.transport,kalshi=self.transport,
                    recovery=self.recovery,preload=self.transport)
        self.transport.assert_not_called()
        self.assertFalse((self.root/'periodic-v1/health.json').exists())

    def test_in_window_collection(self):
        header=('program_id,division,conference,espn_id,location,display_name,espn_code,'
                'kalshi_label,kalshi_suffix,example_ticker')
        registry=chr(10).join([header]+[f'MBB-{i:04},D1,League,{i},{i},{i},T{i},,,'
                                       for i in range(1,366)]).encode()
        def saved(url):
            if url.startswith(jobs.ncaa_collect.API):
                return 200,b'{"markets":[],"cursor":""}'
            return 200,b'{"events":[]}'
        folder, report, review=jobs.ncaa_tick(self.archive,registry,clock=lambda:jobs.START,
                       transport=saved,pause=lambda n:None,recovery=self.recovery)
        self.assertFalse(review)
        self.assertEqual(report['authority'],'none')
        self.assertEqual(len(report['days']),8)
        self.assertEqual(len(list(folder.glob('*.raw'))),9)
