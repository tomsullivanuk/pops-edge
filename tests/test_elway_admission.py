import json
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import elway_admission as admission
import elway_shadow as shadow
import nfl_excel_import as excel
import nfl_forecast_import as source
import nfl_refresh
import phone_alerts
import scheduled_operations
from edge_ops import Watch
from tests.test_nfl_activity import raw, trade
from tests.test_saved_reader import ReaderFixture


class Admission(ReaderFixture):
    def setUp(self):
        super().setUp()
        self.w = self.start(operations=True)
        self.data = self.w.data
        self.state = self.config.state/'elway-watch'
        self.root = self.base/'ELWAY-shadow'
        self.root.mkdir(mode=0o700)
        self.now = datetime.fromisoformat('2027-01-01T22:40:00+00:00')
        self.games = []
        teams = sorted(source.TEAMS)
        for week in (16,17,18):
            for index in range(16):
                self.games.append(dict(week=week, season=2026, home=teams[index*2],
                    away=teams[index*2+1], neutral=False, game_id=str(len(self.games)),
                    kickoff={16:'2026-12-27T19:00:00Z',17:'2027-01-03T19:00:00Z',18:None}[week]))
        self.games[16]['kickoff'] = '2026-12-31T23:00:00Z'
        self.enterContext(patch.object(shadow, 'schedule', return_value=self.games))
        clock = self.enterContext(patch.object(admission, 'datetime'))
        clock.now.return_value = self.now
        self.enterContext(patch.object(source,'now',return_value=self.now.isoformat()))
        self.enterContext(patch.object(nfl_refresh.kalshi,'utc',return_value=self.now.isoformat()))
        self.old = self.snapshot(16,22)
        self.snap = self.snapshot(17,29)
        book = shadow.workbook(self.old)
        self.key = source.digest(book)
        self.reference = self.w.inbox/'ELWAY.xlsx'
        self.reference.write_bytes(book)
        (self.w.inbox/'activity.csv').write_bytes(raw([trade()]))
        with patch.object(source,'now',return_value='2026-12-23T19:00:00+00:00'):
            excel.prepare(book,'ELWAY.xlsx',self.data/'forecasts')
        (self.state/'baseline.json').write_bytes(source.encode(dict(known=[self.key],baseline=1)))
        self.config_file = self.state/'elway-auto.json'
        self.config_file.write_bytes(source.encode(dict(archive=str(self.root),baseline_sha256=self.key)))
        self.config_file.chmod(0o600)
        self.enterContext(patch.object(self.w,'performance_config',return_value=dict(enabled=True)))
        self.capture(self.old,4)
        self.capture(self.snap,0)

    def snapshot(self, first, day):
        weeks = ['All weeks'] + [f'Week {n}' for n in range(first,19)]
        rows = [[str(g['week']),g['home'],'24.0','51.0%',g['away'],'22.5','48.0%','-1.5','46.5']
                for g in self.games if g['week']>=first]
        text = '\n'.join([shadow.TITLE,'Projected scores for every 2026 regular-season game',
            *weeks, f'{len(rows)} games', 'Wk Home Avg.pts. Winprob. Away Avg.pts. Winprob. Homespread Total(O/U)',
            *['\t'.join(r) for r in rows], 'Note: test',
            ("Updated December 22, 2026 at 6:25 PM EST" if day==22 else "Updated December 29, 2026 at 3:38 PM EST")])
        return dict(url=shadow.URL,html='fixture',weeks=weeks,selection='All weeks',text=text,
                    table=[shadow.LABELS]+rows)

    def capture(self, snap, hours):
        start = self.now - timedelta(hours=hours,minutes=3)
        times = [(start + timedelta(seconds=n)).isoformat() for n in (0,0,10)]
        snap['observed'] = (start+timedelta(seconds=5)).isoformat()
        with patch.object(shadow,'now',side_effect=times):
            shadow.run(self.reference, support=self.base, data=self.data, capture=lambda _:snap)
        self.folder = sorted(self.root.glob('20*'))[-1]

    def check(self):
        return admission.release(self.root,self.data,self.key,self.now)

    def test_receipts_and_stale(self):
        ident,snap,new = self.check()
        self.assertTrue(new)
        self.assertEqual(ident['published'],'2026-12-29T15:38:00-05:00')
        self.assertEqual(excel.parse(shadow.workbook(snap)),shadow.convert(snap))
        with self.assertRaises(ValueError):
            admission.release(self.root,self.data,self.key,self.now+timedelta(hours=5))
        with self.assertRaises(ValueError):
            admission.release(self.root,self.data,self.key,self.now-timedelta(minutes=4))
        for file in ('report.json','capture.json','started.json'):
            p=self.folder/file
            original=p.read_bytes()
            p.write_bytes(b'{}')
            with self.assertRaises((KeyError,ValueError)):
                self.check()
            p.write_bytes(original)
        (self.folder/'failed.json').write_text('{}')
        with self.assertRaises(ValueError):
            self.check()

    def test_incomplete_reversed_conflicting_and_playoff(self):
        for field,value in [('selection','Week 17'), ('table',self.snap['table'][:-1]),
                            ('weeks',['All weeks','Wild Card']),('url','https://example.org')]:
            with patch.dict(self.snap,{field:value}), self.assertRaises(ValueError):
                shadow.compare(self.snap,self.games,shadow.convert(self.old))
        for col,value in ((0,'WC'),(0,'19'),(3,'51.11%'),(3,'90%'),(1,'UNK')):
            rows=[x[:] for x in self.snap['table']]
            rows[1][col]=value
            with patch.dict(self.snap,table=rows),self.assertRaises(ValueError):
                shadow.convert(self.snap)
        with patch.dict(self.games[-1],home=self.games[-1]['away'],away=self.games[-1]['home']),self.assertRaises(ValueError):
            self.check()
        self.snap['table'][1][3]='50.1%'
        excel.prepare(shadow.workbook(self.snap),'manual.xlsx',self.data/'forecasts')
        with self.assertRaisesRegex(ValueError,'Conflicting'):
            self.check()

    def test_watch_writer_release_and_restart(self):
        watch=Watch(self.w,self.state)
        self.config_file.rename(self.state/'disabled')
        self.assertEqual(watch.tick(prepare=None,generate=None)[0],'Watching')
        (self.state/'disabled').rename(self.config_file)
        def step():
            return watch.tick(prepare=None,generate=self.w.generate)[0]
        self.reference.unlink()  # Only the immutable archived baseline remains.
        self.assertEqual(step(),'Settling')
        with self.w.writer(),self.assertRaises(ValueError):
            step()
        self.assertFalse(list(self.state.glob('release-*')))
        with patch.object(nfl_refresh.threading,'Thread') as thread:
            self.assertEqual(step(),'Started')
            args=thread.call_args.kwargs['args']
        proof=json.loads(next(self.state.glob('release-*')).read_bytes())
        self.assertEqual(source.digest(args[0]),proof['forecast_sha256'])
        self.assertEqual(proof['observed'],self.snap['observed'])
        self.assertEqual(step(),'Busy')
        self.w.preload=Mock()
        def released(reason):
            self.assertIsNone(self.w._writer_handle)
            self.assertFalse(self.w.lock.locked())
            with self.w.writer():
                pass
        self.w.preload.request.side_effect=released
        engine=Mock()
        engine.events.return_value=[]
        with patch.object(nfl_refresh,'RefreshPerformance',return_value=engine), \
             patch.object(self.w,'automatic_comparison_week',return_value=17), \
             patch.object(self.w,'capture_performance') as capture, \
             patch.object(self.w,'performance_summary'), \
             patch.object(nfl_refresh.schedule,'capture',return_value=(None,dict(error=None,rows=[dict(kickoff=None)]))):
            self.w.run(*args)
        self.assertEqual(self.w.status['state'],'complete',self.w.status)
        self.assertEqual(capture.call_args.args[3],17)
        self.w.preload.request.assert_called_once()
        watch=Watch(self.w,self.state)
        self.assertEqual(step(),'Watching')
        self.assertEqual(len(list((self.data/'refreshes').glob('*/started.json'))),1)
        self.reference.write_bytes(shadow.workbook(self.old))
        with self.assertRaisesRegex(ValueError, 'not newer'):
            self.w.generate_latest({})
        self.reference.write_bytes(shadow.workbook(self.snap))
        self.assertEqual(step(),'Watching')
        (args[3]/'complete.json').unlink()
        self.assertEqual(step(),'Review')

    def test_missing_newest_never_uses_older_and_failed_manual_not_watermark(self):
        folder = self.data/'refreshes'/'rejected'
        folder.mkdir(parents=True)
        bad = b'invalid workbook'
        with self.assertRaises(Exception):
            excel.prepare(bad,'bad.xlsx',self.data/'forecasts')
        (folder/'started.json').write_bytes(source.encode(dict(forecast_sha256=source.digest(bad))))
        (folder/'failed.json').write_text('{}')
        self.assertTrue(self.check()[2])
        (self.root/'2027-01-01T22-38-01').mkdir()
        with self.assertRaises((ValueError,OSError)):
            self.check()

    def test_same_publication_is_not_a_new_release(self):
        excel.prepare(shadow.workbook(self.snap),'manual.xlsx',self.data/'forecasts')
        self.assertFalse(self.check()[2])
        self.assertEqual(Watch(self.w,self.state).tick(prepare=None,generate=None)[0],'Watching')

    def test_travel_window(self):
        run=Mock()
        end=phone_alerts.TRAVEL_STOP
        for epoch in [end-3600*3-60*23,end,end+86400]:
            scheduled_operations.shadow_tick(datetime.fromtimestamp(epoch,phone_alerts.CT),run,travel=True)
        run.assert_called_once()
        (self.root/'travel-through-feb1.json').write_text(json.dumps(dict(stop=end)))
        self.assertIn('ELWAY shadow',phone_alerts.shadow(self.base,end-1,{}))
        self.assertFalse(phone_alerts.shadow(self.base,end,{}))
