import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from nfl_refresh import Workflow
from nfl_icloud import request_download
from nfl_activity import REQUIRED


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name) / 'com~apple~CloudDocs' / 'NFL'
        folder.mkdir(parents=True)
        self.w = Workflow(tmp.name, folder)
        self.path = self.w.inbox / 'Kalshi-Activity.csv'
        self.path.write_text(','.join(sorted(REQUIRED))+'\n')

    def scan(self, retry=False):
        return self.w.prepare_inputs({'retry': retry})['latest_inputs']

    def test_passive_catalog_and_local_folder_do_not_request(self):
        with patch('nfl_refresh.is_dataless', return_value=True), patch('nfl_icloud.threading.Thread') as start:
            self.assertEqual(self.w.catalog()['latest_inputs']['activity']['state'], 'not_downloaded')
            local = Workflow(self.w.root)
            (local.inbox/'local.xlsx').touch()
            local.prepare_inputs({})
            start.assert_not_called()
        self.assertFalse((self.w.data/'refreshes').exists())

    def test_dedup_and_verify_after_arrival(self):
        renamed = self.path.rename(self.path.with_name('renamed.csv'))
        called = threading.Event()
        def request(path, stamp):
            called.set()
        with patch('nfl_refresh.is_dataless', return_value=True), patch('nfl_icloud.request_download', side_effect=request) as ask:
            with patch.object(Path,'read_bytes',side_effect=AssertionError('opened placeholder')):
                first = self.scan()
                self.assertTrue(called.wait(2))
                self.assertEqual(first['activity']['state'], 'downloading')
                self.assertEqual(first['pnl']['state'], 'downloading')
                self.scan(True)
                ask.assert_called_once_with(renamed, renamed.stat().st_mtime_ns)
                with self.assertRaisesRegex(ValueError,'Not downloaded'):
                    self.w.automatic_inputs(('activity',))
        latest = self.scan()
        self.assertEqual(latest['activity']['state'], 'ready')
        self.assertTrue(latest['activity']['fingerprint'])
        self.assertEqual(latest['pnl']['state'], 'missing')
        self.assertFalse(self.w.downloads.pending)

    def test_timeout_retry_and_newer_replacement(self):
        with patch('nfl_refresh.is_dataless', return_value=True), patch('nfl_icloud.threading.Thread') as start, patch('nfl_icloud.time.monotonic') as clock:
            clock.return_value=10
            self.scan()
            clock.return_value=71
            self.assertEqual(self.scan()['activity']['state'], 'download_failed')
            self.assertEqual(start.call_count,1)
            self.assertEqual(self.scan(True)['activity']['state'], 'downloading')
            self.assertEqual(start.call_count,2)
            newer=self.w.inbox/'Kalshi-Activity-new.csv'
            newer.write_text('bad')
            import os
            os.utime(newer,(self.path.stat().st_mtime+5,)*2)
            self.assertEqual(self.scan()['activity']['name'],newer.name)
            self.assertEqual(start.call_count,3)
        self.assertEqual(self.scan()['activity']['state'],'invalid')

    def test_native_timeout_failure_is_visible(self):
        with patch('nfl_refresh.is_dataless',return_value=True), patch('nfl_icloud.threading.Thread') as thread:
            self.scan()
            args=thread.call_args.kwargs['args']
            with patch('nfl_icloud.request_download',side_effect=subprocess.TimeoutExpired('request',8)):
                self.w.downloads._request(*args)
            self.assertIn('timed out',self.scan()['activity']['message'])
            self.assertEqual(self.scan(True)['activity']['state'],'downloading')

    def test_path_is_data_and_symlinks_are_rejected(self):
        with patch('nfl_icloud.sys.platform','darwin'), patch('nfl_icloud.subprocess.run') as run:
            run.return_value.returncode=0
            run.return_value.stdout='true\n'
            stamp=self.path.stat().st_mtime_ns
            self.assertIsNone(request_download(self.path,stamp))
            self.assertEqual(run.call_args.args[0][-1],str(self.path))
            run.return_value.stdout='false\n'
            self.assertIn('could not start',request_download(self.path,stamp))
            link=self.path.with_name('other.csv')
            link.symlink_to(self.path)
            self.assertIn('changed',request_download(link,stamp))
            self.assertEqual(run.call_count,2)
