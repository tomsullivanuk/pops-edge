"""An advance-only observation must not replace a scheduled or failed receipt."""
import hashlib
import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from cooper_archive import extract, read_page
from cooper_inbox import scan
from ncaa_view import advance_observation
from tests.test_cooper_offline import fake


class SupervisedAdvance(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.day = '2027-01-03'
        self.now = datetime.fromisoformat('2027-01-01T10:00:00-06:00')
        self.base = self.root/'COOPER'/'attempts'/'2027-01-01'
        self.folder = self.base/'supervised'/self.day
        self.target = self.folder/'future'/self.day
        self.target.mkdir(parents=True)
        self.parent = self.folder/'result.json'
        self.data = dict(day='2027-01-01', available_dates=['2027-01-01','2027-01-02',self.day],
                         started='2027-01-01T09:00:00-06:00', finished='2027-01-01T09:00:10-06:00',
                         pages=[], authority='diagnostic only', kind='supervised_advance',
                         targets=[self.day], status='saved_locally')
        # Browser serialization retains the default option. Use the actual
        # selected day and ordered live identity/cell proof for this preview.
        raw = b'Content-Type: text/html; charset=utf-8\r\n\r\n'+fake(25).replace(b'2026-12-22',b'2027-01-01')
        self.archive = self.target/f'COOPER-{self.day}-01.mhtml'
        self.archive.write_bytes(raw)
        parsed, _ = read_page(raw,'.mhtml')
        live = dict(day=self.day, conference='', default_date='2027-01-01',
                    ids=[[t[1] for t in g['teams']] for g in parsed['games']],
                    rows=[list(g['cells']) for g in parsed['games']])
        page = dict(file=self.archive.name, sha256=hashlib.sha256(raw).hexdigest(), rows=25,
                    positions='1–25', terminal=True, selected_date=self.day, live=live,
                    started='2027-01-01T09:00:02-06:00', received='2027-01-01T09:00:03-06:00')
        self.snapshot = dict(day=self.day, observed_date=self.data['day'], lead_days=2,
                             status='complete', games=25, pages=[page], authority=self.data['authority'],
                             started=self.data['started'], finished=self.data['finished'])
        self.snapshot['predictions'] = extract(self.target,self.snapshot,isolate=True)
        self.save()

    def save(self):
        payload = json.dumps(self.snapshot).encode()
        (self.target/'snapshot.json').write_bytes(payload)
        self.data['future'] = {self.day:dict(games=25,sha256=hashlib.sha256(payload).hexdigest())}
        self.parent.write_text(json.dumps(self.data))

    def read(self):
        return advance_observation(self.root,self.day,self.now)

    def test_separate_target_and_original_failure(self):
        old = dict(self.data, started='2027-01-01T08:00:00-06:00', finished='2027-01-01T08:01:00-06:00',
                   available_dates=[self.day], future={self.day:dict(error='archive_mismatch')})
        del old['kind'], old['targets']
        original = self.base/'result.json'
        original.write_text(json.dumps(old))
        received, games, warning = self.read()
        self.assertEqual(received.isoformat(),'2027-01-01T09:00:03-06:00')
        self.assertEqual([g['position'] for g in games],list(range(1,26)))
        self.assertIsNone(warning)
        self.assertEqual(advance_observation(self.root,'2027-01-02',self.now)[1],[])
        self.assertEqual(json.loads(original.read_bytes()),old)

    def test_no_retry_confusion_or_unverified_source(self):
        for changes in (dict(retry=1),dict(kind='daily'),dict(targets=['2027-01-02']),
                        dict(status='needs_review'),dict(window_error='menu_changed'),
                        dict(finished='2027-01-01T11:00:00-06:00')):
            with self.subTest(changes=changes):
                self.parent.write_text(json.dumps(dict(self.data,**changes)))
                self.assertFalse(self.read()[1])
        self.save()
        self.archive.write_bytes(self.archive.read_bytes()[:-10])
        self.assertFalse(self.read()[1])

    def test_missing_live_confirmation_or_changed_identity(self):
        page = self.snapshot['pages'][0]
        for changes in (dict(terminal=None,positions=''),dict(selected_date='2027-01-02'),
                        dict(live=dict(page['live'],ids=page['live']['ids'][::-1]))):
            self.snapshot['pages'][0] = dict(page,**changes)
            self.save()
            self.assertFalse(self.read()[1])

    def test_probability_rejection_preserves_position(self):
        page = fake(25).replace(b'60%',b'90%',1)
        raw = b'Content-Type: text/html; charset=utf-8\r\n\r\n'+page
        with self.assertRaises(ValueError):
            read_page(raw,'.mhtml')
        parsed, _ = read_page(raw,'.mhtml',advance=True,isolate=True)
        self.assertTrue(parsed['terminal'])
        self.assertEqual([g['position'] for g in parsed['games'] if 'issue' in g],[1])

    def test_full_unpaginated_archive_without_capture_receipt(self):
        folder = self.root/'2027-01-01'
        folder.mkdir()
        (folder/self.archive.name).write_bytes(self.archive.read_bytes())
        self.assertIn('waiting_for_manifest',scan(folder,self.root/'imports')['issues'])

    def test_later_initial_timeout_keeps_verified_forecast(self):
        before = self.read()
        archive = self.archive.read_bytes()
        original = dict(self.data, available_dates=[self.day], future={self.day:dict(
            error='TimeoutError', diagnostic=dict(stage='page_range'))},
            finished='2027-01-01T08:15:00-06:00', started='2027-01-01T08:00:00-06:00')
        del original['kind'], original['targets']
        (self.base/'result.json').write_text(json.dumps(original))
        retry = self.base/'advance1'
        retry.mkdir()
        failure = dict(error='TimeoutError', diagnostic=dict(stage='initial_table'))
        attempt = dict(self.data, retry=1, status='needs_review',
                       finished='2027-01-01T09:15:00-06:00', future={self.day:failure})
        del attempt['kind']
        (retry/'result.json').write_text(json.dumps(attempt))
        received, games, warning = self.read()
        self.assertEqual((received, games), before[:2])
        self.assertEqual(len(games),25)
        self.assertIn('initial table', warning[0])
        self.assertEqual(self.archive.read_bytes(), archive)
