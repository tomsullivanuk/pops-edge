"""Saved reader semantics, integrity, safe serving and inert HTTP behavior."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
from http.server import ThreadingHTTPServer
import threading
import requests
import nfl_forecast_import as base
import nfl_refresh
from performance_reader import NFLReader, MLBReader, safe_path, READER_ERRORS, reference_comparison
from tests import test_nfl_performance as nfl_fixture
from tests import test_forecast_reporting_delivery as mlb_fixture


def inventory(root):
    return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}


class NFLReaderTests(unittest.TestCase):
    def setUp(self):
        self.fixture=nfl_fixture.PerformanceTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.root=Path(self.fixture.tmp.name);self.reader=NFLReader(self.root)
    def save(self):
        return self.fixture.engine.save_report(2026,1,self.fixture.clock())

    def test_period_controls_and_read_only_custom_dates(self):
        self.fixture.refresh();self.fixture.finish();r=self.save();before=inventory(self.root)
        dates=self.reader.game_dates(r)
        self.assertTrue(any(dates.values()))
        with patch('requests.get',side_effect=AssertionError('provider request')):
            body=self.reader.render({'period':['custom']}).decode()
            for label in ('Last 7 Days','Last 14 Days','Last 60 Days','Last 90 Days','This Season','Custom Period','From','To','All teams'):
                self.assertIn(label,body)
            self.assertIn('type="date"',body)
            self.assertIn('1 scored pairs',body)
            for q in ({'period':['custom'],'from':[''],'to':['']},
                      {'period':['custom'],'from':['2026-09-11'],'to':['2026-09-01']},
                      {'period':['custom'],'from':['2026-09-01'],'to':['2099-01-01']},
                      {'period':['bogus']},{'team':['NOT_A_TEAM']}):
                self.assertIn('role="alert"',self.reader.render(q).decode())
        self.assertEqual(before,inventory(self.root))
        self.assertEqual(json.loads(self.reader.download(r['report_id'])),r)

    def test_season_renders_one_cumulative_summary_and_match_table(self):
        from copy import deepcopy
        self.fixture.refresh();self.fixture.finish();r=self.save()
        second=deepcopy(r);second['week']=2
        for g in second['games']:g['game_id']+='-week2'
        with patch.object(self.reader,'catalog',return_value=[r,second]),patch.object(self.reader,'selected',side_effect=lambda season,week:r if week==1 else second) as selected,patch.object(self.reader,'game_dates',return_value={}):
            body=self.reader.render({}).decode()
            self.assertIn('Week 1',body);self.assertIn('Week 2',body)
            self.assertEqual(selected.call_count,2)
            self.assertIn('Cumulative',body)
            self.assertEqual(body.count('<table aria-label="Comparison with 50% reference"'),1)
            self.assertEqual(body.count('<table aria-label="Match results"'),1)
            self.assertNotIn('<select name="week"',body)
            self.assertNotIn('<select name="season"',body)
            self.assertEqual(body.count('Download exact weekly report'),2)
            body=self.reader.render({'week':['1']}).decode()
            self.assertNotIn('<h3>Week 2</h3>',body)

    def test_warm_snapshot_reuses_replay_but_rejects_same_size_source_damage(self):
        from nfl_reader_cache import Replay
        self.fixture.refresh();self.fixture.finish();r=self.save()
        original=Replay.replay_report
        calls=[]
        def replay(engine,path):calls.append(path);return original(engine,path)
        before=inventory(self.root)
        with patch.object(Replay,'replay_report',replay),patch('requests.get',side_effect=AssertionError('provider')):
            self.assertNotIn(b'weekly performance unavailable',self.reader.render({}))
            self.assertNotIn(b'weekly performance unavailable',self.reader.render({'period':['custom']}))
            self.assertEqual(len(calls),1)
            self.assertEqual(before,inventory(self.root))
            event=self.fixture.engine.events()[0]
            key=next(iter(event['payload']['files'].values())) if 'files' in event['payload'] else event['payload']['raw']
            p=self.root/'blobs'/key;stat=p.stat();raw=p.read_bytes()
            p.write_bytes(bytes([raw[0]^1])+raw[1:]);os.utime(p,ns=(stat.st_atime_ns,stat.st_mtime_ns))
            self.assertIn(b'weekly performance unavailable',self.reader.render({}))

    def test_streamed_snapshot_limits_and_cleanup(self):
        cache = self.reader.cache
        (self.root/'chunk-test').write_bytes(b'0123456789')
        (self.root/'.lock').touch()
        with patch.object(cache, 'CHUNK_BYTES', 3):
            identity, sizes = cache.scan()
            self.assertEqual(sizes['chunk-test'], 10)
            self.assertTrue(all(type(v) is int for v in sizes.values()))
            self.assertNotIn('.lock', sizes)
            with patch.object(cache, 'MAX_BYTES', sum(sizes.values())):
                cache.prepare()
                snapshot = Path(cache.temporary.name)
                self.assertEqual((snapshot/'chunk-test').read_bytes(), b'0123456789')
                self.assertFalse((snapshot/'.lock').exists())
                self.assertEqual(cache.identity, identity)
                cache.clear()
                self.assertFalse(snapshot.exists())
            with patch.object(cache, 'MAX_BYTES', sum(sizes.values()) - 1):
                with self.assertRaisesRegex(ValueError, 'exceeds'):
                    cache.prepare()

    def test_insufficient_disk_rejects_before_copy(self):
        cache = self.reader.cache
        size = sum(cache.scan()[1].values())
        with patch('nfl_reader_cache.shutil.disk_usage') as usage, patch.object(
                cache, 'scan', wraps=cache.scan) as scan:
            usage.return_value.free = size + cache.FREE_RESERVE - 1
            with self.assertRaisesRegex(ValueError, 'Insufficient temporary disk'):
                cache.prepare()
            scan.assert_called_once_with()
            self.assertFalse(usage.call_args.args[0].exists())
            self.assertIsNone(cache.identity)

    def test_change_after_copy_discards_snapshot(self):
        cache = self.reader.cache
        scan = cache.scan
        paths = []
        def changing(destination=None):
            result = scan(destination)
            if destination is not None:
                paths.append(destination)
                (self.root/'new-event').write_bytes(b'changed')
            return result
        with patch.object(cache, 'scan', changing):
            with self.assertRaisesRegex(ValueError, 'changed while reading'):
                cache.prepare()
        self.assertFalse(paths[0].exists())
        self.assertIsNone(cache.engine)
        self.assertIsNone(cache.identity)

    def test_failed_copy_cleans_up_and_can_retry(self):
        cache = self.reader.cache
        stream = cache._stream
        outputs = []
        def interrupted(path, target, remaining):
            result = stream(path, target, remaining)
            if target is not None:
                outputs.append(target)
                raise OSError('copy interrupted')
            return result
        with patch.object(cache, '_stream', interrupted):
            with self.assertRaisesRegex(OSError, 'copy interrupted'):
                cache.prepare()
        self.assertFalse(outputs[0].exists())
        self.assertIsNone(cache.temporary)
        self.assertIsNotNone(cache.prepare())
        cache.clear()

    def test_snapshot_detects_mutation_during_read(self):
        self.fixture.refresh();self.fixture.finish();self.save()
        original=self.reader._render
        def changing(q):
            result=original(q);(self.root/'new-file').write_bytes(b'changed');return result
        with patch.object(self.reader,'_render',changing):
            self.assertIn(b'changed while reading',self.reader.render({}))

    def test_cumulative_uses_game_weights_and_preserves_ties(self):
        from copy import deepcopy
        self.fixture.refresh();self.fixture.finish();r=self.save()
        second=deepcopy(r);second['week']=2
        g=second['games'][0];g['game_id']+='second';g['scores']['elway_error']='0';g['scores']['kalshi_error']='0';g['outcome']['payout']='0.5'
        third=deepcopy(g);third['game_id']+='third';second['games'].append(third);second['paired_games']=2
        body=self.reader._cumulative([r,second],r['games']+second['games'])
        self.assertIn('<td>0.12</td>',body)  # .366025 / 3, not / 2
        self.assertIn('<td>0.08</td>',body)  # one win and two ties: .25 / 3
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            self.reader._cumulative([r,r],r['games']+r['games'])

    def test_parallel_readers_and_new_report_invalidate(self):
        from concurrent.futures import ThreadPoolExecutor
        self.fixture.refresh();self.fixture.finish();self.save()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(self.reader.render,[{},{}]))
        self.assertEqual(results[0],results[1]);old=self.reader.cache.identity
        self.fixture.clock.value='2026-09-11T04:00:00+00:00';self.save()
        self.assertNotIn(b'weekly performance unavailable',self.reader.render({}))
        self.assertNotEqual(old,self.reader.cache.identity)

    def test_warm_deleted_dependency_and_alias_fail_closed(self):
        self.fixture.refresh();self.fixture.finish();self.save()
        self.reader.render({})
        p=self.root/'activation.json';raw=p.read_bytes();p.unlink()
        self.assertIn(b'weekly performance unavailable',self.reader.render({}))
        p.write_bytes(raw);self.reader.render({})
        copy=self.root/'activation-copy';copy.write_bytes(raw);p.unlink();p.symlink_to(copy)
        self.assertIn(b'Aliased',self.reader.render({}))

    def test_warm_corrupt_report_and_capacity_fail_closed(self):
        self.fixture.refresh();self.fixture.finish();r=self.save();self.reader.render({})
        p=self.root/'reports'/(r['report_id']+'.json');p.write_bytes(b'{}')
        self.assertIn(b'identity is invalid',self.reader.render({}))
        with patch.object(self.reader.cache,'MAX_BYTES',1):
            self.assertIn(b'exceeds',self.reader.render({}))

    def test_cached_replay_matches_original_engine_exactly(self):
        from nfl_reader_cache import Replay
        self.fixture.refresh();self.fixture.finish();r=self.save()
        self.reader.render({})
        engine=self.reader.cache.engine
        self.assertIsInstance(engine,Replay)
        self.assertEqual(engine.replay_report(engine.root/'reports'/(r['report_id']+'.json')),r)
        self.assertEqual(self.reader.download(r['report_id']),(self.root/'reports'/(r['report_id']+'.json')).read_bytes())

    def test_rule_content_change_invalidates_warm_snapshot(self):
        self.fixture.refresh();self.fixture.finish();self.save()
        rule=self.root/'test-rule';rule.write_bytes(b'one')
        with patch('nfl_reader_cache.FILE_TIME_RULE_FILE',rule):
            self.reader.render({});old=self.reader.cache.identity
            rule.write_bytes(b'two');self.reader.render({})
            self.assertNotEqual(old,self.reader.cache.identity)

    def test_clock_rollback_does_not_accept_future_cached_report(self):
        self.fixture.refresh();self.fixture.finish();self.save();self.reader.render({})
        self.reader.cache.engine.clock=lambda:'2026-01-01T00:00:00+00:00'
        self.assertIn(b'boundary is in the future',self.reader.render({}))

    def test_display_dates_ignore_later_events_beyond_saved_prefix(self):
        self.fixture.refresh();self.fixture.finish();r=self.save()
        original=self.reader.game_dates(r)
        events=self.fixture.engine.events()
        from copy import deepcopy
        later=deepcopy(events[-1]);later['id']='later';later['kind']='schedule'
        with patch('nfl_performance.Performance.events',return_value=events+[later]):
            self.assertEqual(self.reader.game_dates(r),original)
    def test_frozen_scores_replay_and_read_only_render(self):
        self.fixture.refresh();self.fixture.finish();r=self.save();before=inventory(self.root)
        with patch('requests.get',side_effect=AssertionError('provider request')):
            html=self.reader.render({'season':['2026'],'week':['1']}).decode()
            self.assertIn('Payout-adjusted Brier score',html);self.assertIn('ELWAY score',html);self.assertIn('1 scored pairs',html);self.assertIn('0.37',html);self.assertIn('0.31',html)
            self.assertNotIn('Unavailable.</p><a download',html)
            self.assertEqual(json.loads(self.reader.download(r['report_id'])),r)
            self.assertIn('Market matching correction: nfl-market-aliases-v2',html)
            self.assertIn(r['legacy_interpretation_id'],html)
        self.assertEqual(before,inventory(self.root))
    def test_match_cells_omit_evaluation_labels_but_details_preserve_them(self):
        import re
        self.fixture.refresh();self.save()
        body=self.reader.render({}).decode()
        match=re.search(r'<tr><td>(.*?)</td>',body).group(1)
        self.assertNotIn('unresolved',match.lower())
        self.assertNotIn('awaiting',match.lower())
        self.assertIn('<dt>Evaluation status</dt><dd>awaiting baseline freeze</dd>',body)
        self.assertIn('<dt>Result</dt><dd>Unresolved result</dd>',body)
        self.fixture.finish();self.save()
        body=self.reader.render({}).decode()
        match=re.search(r'<tr><td>(.*?)</td>',body).group(1)
        self.assertIn('Final:',match);self.assertNotIn('scored',match)
        self.assertIn('<dt>Evaluation status</dt><dd>scored</dd>',body)

    def test_empty_and_no_scored_pair(self):
        self.assertIn(b'No saved weekly reports',self.reader.render({}))
        self.fixture.refresh();self.save();body=self.reader.render({})
        self.assertIn(b'No scored comparison',body);self.assertIn(b'Unavailable',body)
    def test_boundary_not_mtime_and_preserved_correction(self):
        self.fixture.refresh();self.fixture.finish();old=self.save()
        self.fixture.clock.value='2026-09-11T04:00:00+00:00';self.fixture.finish(score=30)
        # finish resets fixture clock; advance it for a later saved boundary.
        self.fixture.clock.value='2026-09-11T04:00:00+00:00';new=self.save()
        os.utime(self.root/'reports'/(old['report_id']+'.json'),(2000000000,2000000000))
        self.assertEqual(self.reader.selected(2026,1)['report_id'],new['report_id'])
        self.assertEqual(json.loads(self.reader.download(old['report_id'])),old)
    def test_tampering_does_not_fall_back(self):
        self.fixture.refresh();self.fixture.finish();r=self.save()
        p=self.root/'reports'/(r['report_id']+'.json');r['means']['elway_error']='0';p.write_text(json.dumps(r))
        self.assertIn(b'digest is invalid',self.reader.render({}))
    def test_same_boundary_conflict_visible(self):
        self.fixture.refresh();self.fixture.finish();r=self.save()
        r['selection_issue']='conflicting fixture'
        r['report_id']=base.digest(base.encode({k:v for k,v in r.items() if k!='report_id'}))
        (self.root/'reports'/(r['report_id']+'.json')).write_bytes(base.encode(r))
        self.assertIn(b'Conflicting saved reports',self.reader.render({}))
    def test_symlink_and_traversal_rejected(self):
        self.fixture.refresh();self.fixture.finish();r=self.save()
        path=self.root/'reports'/(r['report_id']+'.json');copy=self.root/'copy';copy.write_bytes(path.read_bytes());path.unlink();path.symlink_to(copy)
        self.assertIn(b'Aliased',self.reader.render({}))
        with self.assertRaises(ValueError):safe_path(self.root,'../secret')
    def test_fixed_starting_cohort_is_visible_without_scores(self):
        from tests import test_nfl_starting_cohort as cohort
        fixture=cohort.StartingCohortTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        engine=fixture.initialize();engine.save_report(2026,1,cohort.AT)
        body=NFLReader(engine.root).render({})
        self.assertIn(b'14 enrolled of 16 official games',body)
        self.assertIn(b'2 outside starting cohort',body)
        self.assertIn(b'0 scored pairs',body)

    def test_query_does_not_accept_paths_or_multiple_values(self):
        for query in ({'path':['/etc/passwd']},{'week':['1','2']}):
            self.assertIn(b'Select one season',self.reader.render(query))


class NFLDateFilterTests(unittest.TestCase):
    def test_central_inclusive_boundaries_presets_unknown_and_team(self):
        from performance_reader import nfl_filtered
        from datetime import datetime
        cutoff=datetime.fromisoformat('2026-09-22T01:00:00+00:00')
        games=[dict(game_id=str(i),home='ATL',away='LAR',kickoff=t) for i,t in enumerate([
            '2026-09-15T04:59:59+00:00','2026-09-15T05:00:00+00:00',
            '2026-09-22T04:59:59+00:00','2026-09-22T05:00:00+00:00',None])]
        self.assertEqual([g['game_id'] for g in nfl_filtered(games,{'period':['7']},cutoff)],['1','2'])
        self.assertEqual(nfl_filtered(games,{'period':['season']},cutoff),games)
        q={'period':['custom'],'from':['2026-09-15'],'to':['2026-09-21'],'team':['ATL']}
        self.assertEqual([g['game_id'] for g in nfl_filtered(games,q,cutoff)],['1','2'])
        q['from']=['2026-02-30']
        with self.assertRaises(ValueError):nfl_filtered(games,q,cutoff)


class MLBReaderTests(unittest.TestCase):
    def setUp(self):
        self.fixture=mlb_fixture.DeliveryTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.ref=self.fixture.generate();self.root=self.fixture.output;self.reader=MLBReader(self.root)
    def test_existing_reader_and_links_are_read_only(self):
        before=inventory(self.root)
        with patch('requests.get',side_effect=AssertionError('network')):
            assets,state=self.reader.assets();self.assertIn('entry.html',assets)
            self.assertIn(self.ref['package_id'],assets['entry.html'].decode())
            for name in assets:
                raw,kind=self.reader.asset(name);self.assertEqual(raw,assets[name])
        self.assertEqual(before,inventory(self.root))
    def test_unreferenced_and_escaped_assets_not_served(self):
        (self.root/'secret.json').write_text('private')
        for name in ('secret.json','../secret.json','%2e%2e/secret.json','anchors/unknown.json'):
            with self.assertRaises(ValueError):self.reader.asset(name)
    def test_damaged_selected_package_visible(self):
        path=self.root/'packages'/self.ref['package_id']/'analysis.json';path.chmod(0o644);path.write_text('{}')
        self.assertIn(b'unavailable',self.reader.render())
        with self.assertRaises(READER_ERRORS):self.reader.asset('entry.html')
    def test_symlink_selected_package_rejected(self):
        folder=self.root/'packages'/self.ref['package_id'];new=self.root/'relocated';folder.chmod(0o755);folder.rename(new);folder.symlink_to(new,target_is_directory=True)
        self.assertIn(b'Aliased',self.reader.render())


class ReaderHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),nfl_refresh.handler(nfl_refresh.Workflow(self.root),'test',self.root/'mlb-reports'))
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.url='http://127.0.0.1:'+str(self.server.server_port)
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
    def test_navigation_missing_roots_and_no_writes(self):
        before=inventory(self.root)
        for sport,bet in [('nfl','/'),('mlb','/mlb')]:
            html=requests.get(self.url+bet).text
            self.assertIn('href="/performance/'+sport+'"',html);self.assertNotIn('__PRODUCT_NAV__',html)
            page=requests.get(self.url+'/performance/'+sport)
            self.assertEqual(page.status_code,200);self.assertIn('unavailable' if sport=='mlb' else 'No saved',page.text)
        self.assertEqual(inventory(self.root),before)
        self.assertFalse((self.root/'Data/NFL/performance').exists())
        self.assertEqual(requests.get(self.url+'/performance/nfl',headers={'Host':'evil.test'}).status_code,403)
        self.assertEqual(requests.get(self.url+'/performance/mlb/saved/secret.json').status_code,404)


class ReferenceComparisonTests(unittest.TestCase):
    def test_same_population_wins_ties_and_empty(self):
        from decimal import Decimal
        report={'games':[{'state':'scored','outcome':{'payout':'1'}},
                         {'state':'scored','outcome':{'payout':'0'}},
                         {'state':'unresolved-outcome','outcome':None}],
                'paired_games':2,'means':{'elway_error':'0.20','kalshi_error':'0.30'}}
        self.assertEqual(reference_comparison(report),(Decimal('.25'),Decimal('.05'),Decimal('-.05')))
        report['games'][1]['outcome']['payout']='0.5'
        self.assertEqual(reference_comparison(report)[0],Decimal('.125'))
        report['games']=[];report['paired_games']=0
        self.assertEqual(reference_comparison(report),(None,None,None))
    def test_mismatched_count_is_rejected(self):
        with self.assertRaises(ValueError):
            reference_comparison({'games':[],'paired_games':1})
