import base64
from dataclasses import replace
import hashlib
import json
import shutil
from unittest.mock import patch

from tests.test_saved_reader import ReaderFixture
from tests.test_nfl_activity import raw, trade
from tests import test_mlb_performance_view as mlb
import saved_reader as web
from saved_collection import SavedCollection


class ReaderBindings(ReaderFixture):
    def test_upload_is_local_create_only_and_inert(self):
        local = self.config.root/'Downloads/NFL'
        local.mkdir(parents=True)
        workflow = self.start(enable_nfl=True)
        payload = dict(name='Activity.csv', kind='activity', data=base64.b64encode(raw([trade()])).decode())
        def send(**kw):
            return self.request('/api/nfl/upload', json.dumps(dict(payload, **kw)).encode(), self.auth)[0]
        with patch('nfl_refresh.Workflow.generate', side_effect=AssertionError):
            self.assertEqual(send(name='../file.csv'), 400)
            self.assertEqual(send(name='bad.xlsx', kind='forecast'), 400)
            self.assertEqual(send(), 200)
            self.assertEqual(send(), 200)
            target, = local.glob('upload-*')
            self.assertEqual(target.read_bytes(), raw([trade()]))
            self.assertEqual(len(list((self.config.state/'uploads').glob('*.json'))), 2)
            target.write_bytes(b'different')
            self.assertEqual(send(), 400)
            self.assertEqual(target.read_bytes(), b'different')
        self.assertEqual(list(self.config.inbox.iterdir()), [])
        self.assertFalse((workflow.data/'refreshes').exists())

    def test_incomplete_refresh_and_exclusive_writes(self):
        folder = self.config.root/'Data/NFL/refreshes/example'
        folder.mkdir(parents=True)
        (folder/'started.json').write_text('{"at":"2026-09-10T00:00:00Z"}')
        workflow = self.start(enable_nfl=True)
        self.assertEqual(json.loads(self.request('/api/state')[1])['status']['state'], 'attention')
        with workflow.writer():
            with self.assertRaisesRegex(ValueError, 'Another NFL'):
                workflow.generate({})
        with self.assertRaises(ValueError):
            workflow.generate({})
        with workflow.writer():
            self.assertEqual(self.request('/api/accounting-latest', b'{"file":"x"}', self.auth)[0], 400)

    def test_saved_regular_and_postseason_collection(self):
        attempt = 'a'*32
        obs = json.dumps(dict(observed_at='2026-09-10T00:00:00Z', availability='available')).encode()
        state = dict(attempt_id=attempt, collection_sha256=hashlib.sha256(obs).hexdigest(),
                     package=dict(package_id='one'), postseason_package=dict(package_id='two'))
        folder = self.config.mlb/'updates'/attempt
        folder.mkdir(parents=True)
        (folder/'attempt.json').write_text(json.dumps(state))
        (folder.parent/'current.json').write_text(json.dumps(state))
        (folder/'collection.json').write_bytes(obs)
        store = SavedCollection(self.config.mlb)
        self.start()
        for package in ('one', 'two'):
            self.assertEqual(store.observation(state, package), json.loads(obs))
        self.assertIsNone(store.observation(state, 'other'))
        self.assertEqual(json.loads(self.request('/api/mlb/performance/update')[1]), state)
        url = '/performance/mlb/update/evidence/'+attempt+'/collection.json'
        self.assertEqual(self.request(url), (200, obs))
        (folder/'collection.json').write_bytes(b'{}')
        self.assertEqual(self.request(url)[0], 400)
        with self.assertRaises(ValueError):
            store.observation(state, 'one')

    def test_nfl_report_and_alias_guard(self):
        from tests.test_nfl_performance import PerformanceTests
        fixture = PerformanceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.refresh()
        fixture.finish()
        report = fixture.engine.save_report(2026, 1, fixture.clock())
        root = self.config.root/'Data/NFL/performance'
        shutil.copytree(fixture.engine.root, root)
        with self.assertRaises(ValueError):
            web.make_handler(replace(self.config, state=root), cache=True)
        self.start(cache=True)
        path = report['report_id']+'.json'
        self.assertEqual(self.request('/performance/nfl/report/'+path), (200, (root/'reports'/path).read_bytes()))
        self.assertTrue((self.config.state/'derived-cache').is_dir())
        self.assertFalse((root/'derived-cache').exists())

    def test_mlb_route_preserves_package_and_has_no_update_control(self):
        fixture = mlb.MatchReader()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.config = replace(self.config, mlb=fixture.root)
        before = fixture.fixture.inventory(fixture.root)
        self.start()
        code, page = self.request('/performance/mlb')
        self.assertEqual(code, 200)
        self.assertIn(b'Average Brier score', page)
        self.assertNotIn(b'id="update-report"', page)
        expected = web.MLBReader(fixture.root).render().replace(
            b'<a href="/performance/ncaa">NCAA</a>', b'')
        self.assertEqual(page, expected)
        self.assertNotIn(b'href="/performance/ncaa"', page)
        self.assertIn(b'href="/operations"', page)
        self.assertEqual(before, fixture.fixture.inventory(fixture.root))
