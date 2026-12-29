import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from types import SimpleNamespace

import edge_health as health
from edge_ops import Dashboard
from cooper_health import assess


class Snapshot(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)

    def test_passive(self):
        w=SimpleNamespace(data=self.root/'data',comparison_store=self.root/'store',
                          generate=Mock(side_effect=AssertionError))
        board=Dashboard(w,support=self.root,state=self.root/'watch',mlb_state=self.root)
        board.collect()
        page=board.render().decode()
        self.assertIn(health.MARK,page)
        self.assertIn('ESPN',page)
        self.assertIn('COOPER',page)
        self.assertIn('Kalshi activity unavailable',page)
        w.generate.assert_not_called()
        self.assertEqual([],list(self.root.iterdir()))

    def test_capture_health(self):
        now=datetime.fromisoformat('2026-12-29T08:29:00-06:00')
        def status(t):
            return assess(self.root,self.root/'inbox',t)[0]
        self.assertEqual(status(now),'DISABLED')
        (self.root/'enabled').touch()
        self.assertEqual(status(now),'PENDING')
        folder=self.root/'attempts'/'2026-12-29'
        folder.mkdir(parents=True)
        later=now.replace(minute=30)
        self.assertEqual(status(later),'INCOMPLETE')
        (folder/'result.json').write_text(json.dumps(dict(day='2026-12-29',status='needs_review',
            reason='TimeoutError',started=now.isoformat(),finished=later.isoformat())))
        self.assertEqual(status(later),'FAILED')

    def test_no_listener_or_thread(self):
        self.assertFalse(hasattr(Dashboard, 'start'))
        self.assertFalse(hasattr(Dashboard, 'loop'))

    def test_dispatch_failure_remains_visible(self):
        report=health.run(self.root,lambda:'',diagnose=Mock(side_effect=OSError))
        self.assertTrue(report['investigation_failed'])
        self.assertIn('Reader',report['active'])
