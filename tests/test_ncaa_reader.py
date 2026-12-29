import json
from datetime import datetime
from unittest.mock import patch

import ncaa_scores
import saved_reader
from tests.test_saved_reader import ReaderFixture


class NCAAReader(ReaderFixture):
    def test_optional(self):
        self.start()
        self.assertNotIn(b'href="/ncaa"', self.html)
        self.assertEqual(self.request('/ncaa')[0], 404)
        self.file.write_text(json.dumps(dict(self.paths, port=0, ncaa=str(self.base))))
        with self.assertRaises(ValueError):
            saved_reader.Config.load(self.file)

    def test_saved_only(self):
        saved = self.base/'saved'
        saved.mkdir()
        self.file.write_text(json.dumps(dict(self.paths, port=0, ncaa=str(saved))))
        self.config = saved_reader.Config.load(self.file)
        self.start()
        self.assertIn(b'href="/ncaa"', self.html)
        with patch('ncaa_view.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime.fromisoformat('2026-12-29T04:21:00+00:00')
            for path in ['/ncaa', '/performance/ncaa']:
                self.assertEqual(self.request(path, headers=[('Host', 'remote')])[0], 403)
                self.assertEqual(self.request(path, b'{}', self.auth)[0], 405)
                status, data = self.request(path)
                self.assertEqual(status, 200)
                self.assertIn(b'2026-12-28', data)
                self.assertNotIn(b'__SLATE__', data)
                for query in ['date=', 'date=2026-12-28&date=2026-12-28', 'x=1', 'date=2027-01-04']:
                    self.assertEqual(self.request(path+'?'+query)[0], 400)
            self.assertEqual(self.request('/ncaa?date=2027-01-03')[0], 200)
            self.assertEqual(self.request('/performance/ncaa?date=2026-12-29')[0], 400)
        self.assertEqual(list(saved.iterdir()), [])

    def test_diagnostic_scoring(self):
        self.assertEqual(ncaa_scores.metric(50, 1), dict(p=50, correct=None, loss=.25))
        self.assertEqual(ncaa_scores.metric(70, 0), dict(p=70, correct=False, loss=.49))
        with self.assertRaises(ValueError):
            ncaa_scores.metric(101, 1)
