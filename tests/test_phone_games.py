from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from phone_games import game, section, publish, nfl_reports, college, baseball
from phone_schema import validate_games
from phone_viewer import render
from phone_export import project
from tests.test_phone_viewer import fixture


def sample(t):
    d = '2027-01-01'
    return dict(version='games-1',built=t,
        NFL=section([game('Board','KC','SEA',day=d,model=.7,market=.65),
                     game('Report','KC','SEA',day=d,final=[7,10],model=.7,market=.65,
                          model_loss=.09,market_loss=.1225)]),
        MLB=section([game('Regular','BAL','NYM',day=d,market=.5,final=[2,1],market_loss=.25)]),
        NCAA=section([game('Pregame','UIC','BEL',day=d,model=.4),
                      game('Unverified','UNK','UNK',day=d),
                      game('Advance','UK','UNC',day=d,model=.49),
                      game('History','UK','UNC',day=d,model=.6,model_loss=.16,final=[60,70])]))


class Games(unittest.TestCase):
    def test_privacy(self):
        t = 1800000000
        for k,v in [('home','<svg>'),('away','SECRET'),('model',True),('minute',1440),
                    ('market',float('nan')),('final',[0,0]),('token','SECRET'),('day','file:///')]:
            data = sample(t)
            data['NFL']['rows'][0][k]=v
            with self.assertRaises(ValueError):
                validate_games(data,t)
        data = sample(t)
        data['NCAA']['rows'][1]['market']=.5
        with self.assertRaises(ValueError):
            validate_games(data,t)

    def test_publish_and_age(self):
        t = 1700000000
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            data=sample(t)
            publish(data,root)
            self.assertEqual(data,json.loads((root/'games.json').read_bytes()))
            for age in (0,300,3600):
                page=render(project(fixture(t+age),t+age),t+age,data,expanded=True).decode()
                self.assertEqual('Stale games snapshot' in page,age==300)
                self.assertEqual('UIC vs BEL' in page,age<3600)
                self.assertNotIn('SECRET',page)
                if age<3600:
                    self.assertIn('0.1225',page)
                    self.assertIn('0 of 1 shown scored in pairs',page)

    def test_saved_nfl_replay(self):
        from tests import test_performance_reader as source
        case=source.NFLReaderTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.fixture.refresh()
        case.fixture.finish()
        case.save()
        before=source.inventory(case.root)
        rows,_,_,_=nfl_reports(case.root,datetime(2027,1,1,tzinfo=timezone.utc))
        self.assertEqual(sum(r['market_loss'] is not None for r in rows),1)
        self.assertEqual(source.inventory(case.root),before)
        validate_games(dict(sample(1800000000),NFL=section(rows)),1800000000)

    def test_saved_ncaa(self):
        from tests import test_ncaa_game_day as source
        case=source.GameDayIdentity()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.save()
        import ncaa_view
        teams=ncaa_view.current_teams(case.csv.parent.parent)
        with patch('ncaa_aliases.load_registry',return_value=teams):
            result=college(case.root,case.now)
        rows=[r for r in result['rows'] if r['kind']=='Pregame']
        self.assertEqual(len(rows),13)
        self.assertEqual((rows[0]['away'],rows[0]['model'],rows[0]['market']),('T82',.4,None))
        self.assertNotIn('illinoischicago',json.dumps(result))
        validate_games(dict(sample(1800000000),NCAA=result),1800000000)

    def test_saved_mlb_illustration_withheld(self):
        from tests import test_mlb_performance_view as source
        case=source.MatchReader()
        case.setUp()
        self.addCleanup(case.doCleanups)
        source.prepare(case.root,case.fixture.archive.root,case.root/'matches')
        now=datetime(2027,1,1,tzinfo=timezone.utc)
        self.assertFalse(baseball(case.root,now)['rows'])
        from mlb_performance_view import _retained
        def saved(*args):
            report, projections, envelope, path, receipt = _retained(*args)
            return report, projections, dict(envelope,synthetic_validation=False), path, receipt
        def named(*args):
            # The synthetic archive uses fictional participant IDs.
            return [dict(r,away='mlb-team:108',home='mlb-team:109') for r in source.validate(*args)]
        with patch('mlb_performance_view._retained',side_effect=saved), patch('mlb_performance_view.validate',side_effect=named):
            result=baseball(case.root,now)
        self.assertEqual(len(result['rows']),1)
        validate_games(dict(sample(1800000000),MLB=result),1800000000)

    def test_board_has_no_activity_or_actions(self):
        from tests import test_nfl_comparison_board as source
        from phone_games import nfl
        saved=source.b.derive(*source.inputs(),source.AT)
        saved['activity']={'note':'PRIVATE'}
        with patch('nfl_predictions.folders',return_value=['fixture']), patch(
                'phone_games.sport_board',return_value=saved), patch(
                'phone_games.nfl_reports',side_effect=ValueError):
            result=nfl(Path('.'),Path('.'),datetime.fromisoformat(source.AT))
        self.assertTrue(result['limited'])
        self.assertEqual(result['rows'][0]['home'],'SEA')
        self.assertIsNotNone(result['rows'][0]['market'])
        self.assertNotIn('PRIVATE',json.dumps(result))
        validate_games(dict(sample(1800000000),NFL=result),1800000000)

    def test_coverage_warnings(self):
        from phone_games import mlb_coverage, nfl_coverage
        from performance_reader import WEEK2_2026_FORECAST
        from types import SimpleNamespace
        report=SimpleNamespace(coverages=[SimpleNamespace(unknown_calendar_dates=['2026-10-11'])])
        self.assertEqual(mlb_coverage(report,dict(scored_ids=[1],eligible_ids=[1])),(True,True))
        r=dict(season=2026,week=2,paired_games=1,population=1,
               selected_forecast=dict(semantic=WEEK2_2026_FORECAST))
        self.assertEqual(nfl_coverage(r),(True,True))
        self.assertEqual(nfl_coverage(dict(r,week=3,population=2)),(True,False))
        t=1800000000
        data=sample(t)
        data['NFL'].update(limited=True,warning='week2')
        data['MLB'].update(limited=True,warning='calendar')
        page=render(project(fixture(t),t),t,data,expanded=True).decode()
        self.assertIn('Calendar coverage is unverified',page)
        self.assertIn('September 17 workbook',page)
        self.assertIn('Second listed · BEL',page)

    def test_cache_invalidates_same_size_corruption(self):
        from tests import test_performance_reader as source
        from phone_games import ReportCache
        case=source.NFLReaderTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.fixture.refresh()
        case.fixture.finish()
        r=case.save()
        now=datetime(2027,1,1,tzinfo=timezone.utc)
        cache=ReportCache()
        rows=cache.read(case.root,now)
        with patch('phone_games._reports',side_effect=AssertionError('unexpected replay')):
            self.assertEqual(rows,cache.read(case.root,now))
        path=case.root/'reports'/(r['report_id']+'.json')
        original=path.read_bytes()
        path.write_bytes(b'!'+original[1:])
        with self.assertRaises(ValueError):
            cache.read(case.root,now)
        self.assertIsNone(cache.saved)
        path.write_bytes(original)
        self.assertEqual(rows,cache.read(case.root,now))

    def test_slow_build_keeps_prior_timestamp(self):
        from phone_games import refresh, ReportCache
        from datetime import timedelta
        with tempfile.TemporaryDirectory() as temp:
            d=Path(temp).resolve()
            t=datetime(2026,9,1,12,tzinfo=timezone.utc)
            publish(sample(int(t.timestamp())),d)
            before=(d/'games.json').read_bytes()
            with patch('phone_games.build',return_value=sample(int(t.timestamp())+1)):
                with self.assertRaises(ValueError):
                    refresh([],d,ReportCache(),clock=iter([t,t+timedelta(minutes=5)]).__next__)
            self.assertEqual((d/'games.json').read_bytes(),before)

    def test_private_worker_no_overlap(self):
        import fcntl
        from phone_games import worker
        with tempfile.TemporaryDirectory() as temp:
            roots=[Path(temp).resolve()/str(i) for i in range(6)]
            for root in roots:
                root.mkdir(mode=0o700)
            with patch.object(tempfile,'tempdir',temp), (roots[-1]/'worker.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    worker(roots[:4],*roots[4:])
                with self.assertRaises(ValueError):
                    worker(roots[:4],roots[0],roots[-1])
