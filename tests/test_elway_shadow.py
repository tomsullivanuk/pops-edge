import fcntl
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import elway_shadow as s


class Shadow(unittest.TestCase):
    def setUp(self):
        self.snap = dict(url=s.URL, selection="All weeks", weeks=["All weeks", "Week 16"],
            observed="2026-12-26T18:00:00+00:00", html="<synthetic>",
            text="\n".join([s.TITLE, "Projected scores for every 2026 regular-season game",
                  "2 games", "Note: test", "Updated December 22, 2026 at 6:25 PM EST"]),
            table=[s.LABELS[:], ["16", "GB", "21", "50.0%", "MIN", "21", "49.5%", "PK", "42"],
                   ["16", "KC", "19", "40.0%", "DEN", "23", "59.5%", "+4", "42"]])
        self.games = [dict(week=16, home=r[1], away=r[4], neutral=False, kickoff=k)
                      for r, k in zip(self.snap["table"][1:], [None, "2026-12-27T19:00:00Z"])]
        self.base = s.convert(self.snap)

    def check(self):
        return s.compare(self.snap, self.games, self.base)

    def test_order(self):
        self.snap["table"][1:] = self.snap["table"][:0:-1]
        self.assertEqual(self.check()["status"], "unchanged")

    def test_changes(self):
        self.snap["text"] = self.snap["text"].replace("22,", "23,")
        self.assertEqual(self.check()["status"], "timestamp-only")
        for row in self.snap["table"][1:]:
            row[3] = "39.0%"
        self.assertEqual(self.check()["future_changes"], [(16, "KC", "DEN")])
        self.games[1]["kickoff"] = self.snap["observed"]
        self.assertEqual(self.check()["future_changes"], [])
        self.assertEqual(len(self.check()["changed"]), 2)

    def test_reject(self):
        import copy
        for a,b in [("22,", "21,"), ("22,", "29,"), ("EST", "EDT"), ("Updated", ""),
                    ("2 games", "1 games"), ("Note:", "")]:
            with patch.dict(self.snap, text=self.snap["text"].replace(a,b)):
                with self.assertRaises(ValueError):
                    self.check()
        for index, val in [(3,"0.5"), (3,"51%"), (3,"48%"), (1,"KC"), (4,"NYJ"),
                           (8,"nan"), (0,"16N"), (3,"50.01%")]:
            rows = copy.deepcopy(self.snap["table"])
            rows[1][index] = val
            with patch.dict(self.snap, table=rows):
                with self.assertRaises(ValueError):
                    self.check()
        for change in [dict(selection="Week 16"), dict(weeks=["All weeks"]),
                       dict(table=self.snap["table"][1:]), dict(url="login")]:
            with patch.dict(self.snap, **change):
                with self.assertRaises(ValueError):
                    self.check()

    def test_coverage(self):
        self.snap["table"].pop()
        self.snap["text"] = self.snap["text"].replace("2 games", "1 games").replace("22,", "23,")
        for kickoff in (None, "2026-12-28T00:00:00Z"):
            self.games[1]["kickoff"] = kickoff
            with self.assertRaisesRegex(ValueError, "missing upcoming"):
                self.check()
        self.games[1]["kickoff"] = "2026-12-24T00:00:00Z"
        self.assertEqual(len(self.check()["removed"]), 1)

    def test_attempts(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as d, patch.object(s, "schedule", return_value=self.games):
            capture=Mock(side_effect=[TimeoutError(),self.snap,self.snap])
            ref = Path(d) / "reference.xlsx"
            book = s.openpyxl.Workbook()
            sheet = book.active
            for line in self.snap["text"].splitlines()[:3]:
                sheet.append([line])
            sheet.append(s.HEAD)
            sheet.append([None])
            sheet.append([16,"GB",21,.5,"MIN",21,.495,"PK",42])
            sheet.append([16,"KC",19,.4,"DEN",23,.595,4,42])
            for line in self.snap["text"].splitlines()[3:]:
                sheet.append([line])
            book.save(ref)
            before = ref.read_bytes()
            with self.assertRaises(TimeoutError):
                s.run(ref,support=Path(d),data=Path(d),capture=capture)
            failed, = Path(d).rglob("failed.json")
            self.assertEqual(json.loads(failed.read_bytes())["authority"], "none")
            self.assertEqual(s.run(ref,support=Path(d),data=Path(d),capture=capture)["status"], "unchanged")
            self.assertEqual(s.run(ref,support=Path(d),data=Path(d),capture=capture)["since_previous"], "unchanged")
            self.assertEqual(list(Path(d).rglob("*.xlsx")), [ref])
            self.assertEqual(before, ref.read_bytes())
            self.assertEqual(len(list(Path(d).rglob("report.json"))), 2)
            with (Path(d)/"ELWAY-shadow"/"lock").open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    s.run(ref,support=Path(d),data=Path(d),capture=capture)
