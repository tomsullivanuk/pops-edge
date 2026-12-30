import hashlib
import json
import sqlite3
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from pe_recovery import Recovery
import phone_alerts
import reader_transfer as transfer


class Transfer(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.src, self.dst = base/'snapshot', base/'stage'
        for name in transfer.HISTORY:
            file = self.src/name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('{}')
        self.rec = Recovery(self.src/'recovery-3a', self.src/'writer')
        self.rec.switch({'enabled': True})
        with self.rec.db() as db:
            db.execute('CREATE TABLE sent(action TEXT PRIMARY KEY, at REAL)')
            db.execute("INSERT INTO sent VALUES ('Reader restart', 123)")
        alert = phone_alerts.fresh()
        alert['mode'] = 'active'
        key = phone_alerts.queue(alert, 42, 'fixture', 'fixture')
        alert['events'][key]['result'] = 'sending'
        (self.src/'phone-alerts/state.json').write_text(json.dumps(alert))
        watch = self.src/'elway-watch'
        watch.mkdir()
        (watch/'baseline.json').write_text('{"baseline":1,"known":[]}')
        (watch/'events.log').write_bytes(b'[1,"Review","previous attempt"]\\n')
        (watch/('a'*64+'.json')).write_text('{"at":1}')

    def test_active_and_paused_sources_preserve_claims_journal_and_alerts(self):
        for enabled in (True, False):
            self.rec.switch({'enabled': enabled})
            target = self.dst.with_name('stage-' + str(enabled))
            before = transfer._snapshot(self.src)
            receipt = transfer.stage_paused(self.src, target)
            self.assertEqual(receipt, json.loads((target/'transfer.json').read_bytes()))
            self.assertEqual(before, transfer._snapshot(self.src))
            for k, raw in before.items():
                self.assertEqual(hashlib.sha256(raw).hexdigest(), receipt['source_sha256'][k])
                dest = target/'preserved'/k if k in transfer.HISTORY else target/k
                self.assertEqual(dest.read_bytes(), raw)
                self.assertFalse(dest.samefile(self.src/k))
            self.assertFalse((target/'phone-alerts').exists())
            staged = Recovery(target/'recovery-3a', target/'writer')
            self.assertFalse(staged.enabled())
            self.assertIsNone(staged.reserve('Reader restart', 'test'))
            with staged.db() as db:
                self.assertEqual(db.execute('SELECT at FROM sent').fetchone()[0], 123)
            alert = phone_alerts.read(target/'preserved/phone-alerts/state.json')
            phone_alerts.deliver(alert, 43, self.fail, lambda state: None)
            self.assertEqual(next(iter(alert['events'].values()))['result'], 'unknown')

    def test_no_overwrite_or_path_alias(self):
        with self.assertRaises(ValueError):
            transfer.stage_paused(self.src, self.src/'new')
        self.dst.mkdir()
        with self.assertRaises(FileExistsError):
            transfer.stage_paused(self.src, self.dst)
        link = self.src/'elway-watch'/('b'*64+'.json')
        link.symlink_to(self.src/transfer.BASELINE)
        with self.assertRaises(ValueError):
            transfer.stage_paused(self.src, self.dst.with_name('other'))

    def test_changed_snapshot_no_receipt(self):
        snapshot = transfer._snapshot
        def change(root):
            data = snapshot(root)
            (root/'recovery-3a/enabled').write_bytes(b'0')
            return data
        with patch.object(transfer, '_snapshot', side_effect=change), self.assertRaises(ValueError):
            transfer.stage_paused(self.src, self.dst)
        self.assertFalse((self.dst/'transfer.json').exists())
        self.assertFalse((self.dst/'recovery-3a/enabled').exists())

    def test_reject_active_writers_and_damage(self):
        ticket = self.rec.reserve('Reader restart', 'fixture')
        with self.assertRaises(ValueError):
            transfer.stage_paused(self.src, self.dst)
        self.rec.finish(ticket, 'Failed')
        wal = self.src/(transfer.JOURNAL+'-wal')
        wal.touch()
        with self.assertRaises(ValueError):
            transfer.stage_paused(self.src, self.dst)
        wal.unlink()
        (self.src/transfer.JOURNAL).write_bytes(b'incomplete')
        with self.assertRaises(sqlite3.DatabaseError):
            transfer.stage_paused(self.src, self.dst)
        self.assertFalse(self.dst.exists())
