"""Game-day pairs from a synthetic archive through both readers and scoring."""
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import html
import json
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cooper_inbox
import ncaa_scores
import ncaa_view
from tests.test_cooper_archive import table


class GameDayPairs(unittest.TestCase):
    day = "2026-12-22"
    receipt = "2026-12-22T16:00:00+00:00"

    def read_pairs(self, cases):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        folder = self.root / (self.day + "-abc123abcd")
        folder.mkdir()
        doc = table(1, len(cases), True)
        main = doc["WebMainResource"]
        rows = main["WebResourceData"].decode().split("<tr>")
        for i, (a, b) in enumerate(cases, 1):
            for team in "AB":
                rows[i] = rows[i].replace(f'title="{team}"', f'title="{team}{i}"')
            for old, new in (("60%", "LEFT"), ("40%", "RIGHT")):
                rows[i] = rows[i].replace(">" + old + "<", ">" + new + "<")
            for label, value in (("LEFT", a), ("RIGHT", b)):
                rows[i] = rows[i].replace(label, html.escape(value) + "%" if value else "")
        main["WebResourceData"] = "<tr>".join(rows).encode()
        raw = plistlib.dumps(doc)
        file = folder / "test.webarchive"
        file.write_bytes(raw)
        page = dict(file=file.name, selected_date=self.day, rows=len(cases),
                    positions=f"1-{len(cases)}", terminal=True, sha256=hashlib.sha256(raw).hexdigest())
        (folder / "manifest.json").write_text(json.dumps(dict(day=self.day, session=folder.name,
            status="saved_locally", games=len(cases), pages=[page])))
        store = self.root / "store"
        with patch.object(cooper_inbox, "now", side_effect=[self.receipt, "2026-12-22T16:30:00+00:00"]):
            result = cooper_inbox.scan(folder, store)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["status"], "ranges_complete")
        self.assertEqual((store / folder.name / (page["sha256"] + ".bin")).read_bytes(), raw)
        summary = dict(games=len(cases), status=result["status"], issues=0)
        both = []
        for scoring in (False, True):
            stamp, games, count = ncaa_view.imported(store / folder.name, self.day, summary,
                datetime.fromisoformat(result["scanned"]), scoring)
            self.assertEqual(stamp, datetime.fromisoformat(self.receipt))
            self.assertEqual((count, len(games)), (1, len(cases)))
            both.append(games)
        return result, both

    def score(self, rows, winner):
        t = datetime.fromisoformat(self.receipt)
        games = deepcopy(rows)
        (self.root / ("schedule-" + self.day + ".json")).touch()
        pre = {str(i): dict(teams=[dict(id=str(i)+k, location=row[k]) for k in "ab"],
               tip=t+timedelta(hours=1), ids=[str(i)+"a", str(i)+"b"], score=None, pre=True)
               for i, row in enumerate(games)}
        finals = {i: dict(e, score=[70, 90] if winner else [90, 70]) for i, e in pre.items()}
        with (patch.object(ncaa_scores, "schedule", side_effect=[pre, finals]),
              patch.object(ncaa_scores, "registry_for", return_value={}),
              patch.object(ncaa_scores, "read", return_value=dict(registry_sha256="x")),
              patch.object(ncaa_scores, "quote", return_value=(60, "")) as quote):
            missing = ncaa_scores.day_rows(self.root, self.day, games, t,
                        [(t-timedelta(minutes=10), self.root)], t+timedelta(hours=4))
            self.assertEqual(missing, 0)
            self.assertEqual(quote.call_count, sum("c" in g for g in games))
        return games

    def test_boundaries_display_and_scoring(self):
        valid = [("49.9","50"), ("50","50"), ("50","50.1"), ("0.4","99.7"), ("99.7","0.4"),
                 ("60","39.900000000001"), ("60","40.099999999999"), ("0","100"), ("100","0"),
                 ("49.95","49.95"), ("50.05","50.05"), ("075.00","25.000"), ("50.00","49.99")]
        result, both = self.read_pairs(valid + [("<1",">99"), (">99","<1")])
        self.assertNotIn("withheld", result)
        for rows in both:
            for row, (a,b) in zip(rows, valid):
                self.assertEqual(row["p"], [float(a), float(b)])
                total = Decimal(a) + Decimal(b)
                if total == 100:
                    self.assertNotIn("normalized", row)
                else:
                    self.assertEqual(row["published"], [a+"%", b+"%"])
                    self.assertEqual(row["normalized"], [float(100*Decimal(x)/total) for x in (a,b)])
            self.assertTrue(all(g["bounded"] for g in rows[-2:]))
        for winner in (0, 1):
            scored = self.score(both[1], winner)
            for g, (a,b) in zip(scored, valid):
                share = Decimal(b)/(Decimal(a)+Decimal(b))
                self.assertAlmostEqual(g["c"]["loss"], float((share-winner)**2), delta=5.1e-13)
                self.assertEqual(g["c"]["correct"], None if Decimal(a)==Decimal(b)
                                 else (Decimal(b)>Decimal(a))==bool(winner))
                self.assertEqual(g["k"], ncaa_scores.metric(60, winner))
            for g in scored[-2:]:
                self.assertFalse({"c","k","mid"}.intersection(g))

    def test_only_failed_pairs_are_excluded(self):
        bad = [("60","39.899999999999"), ("60","40.100000000001"), ("60","39.8"), ("60","40.2"),
               ("100.01","0"), ("101","0"), ("-1","101"), ("0","0"), ("NaN","50"), ("","50"),
               ("<1","<99"), (">100","0"), ("1e1","90"), ("50.0000000000001","50"), ("inf","50")]
        result, both = self.read_pairs([("0.4","99.7")] + bad + [("50","50")])
        self.assertEqual([g["position"] for g in result["withheld"]], list(range(2,17)))
        for rows in both:
            for row in rows[1:-1]:
                self.assertTrue(row["withheld"])
                self.assertEqual(row["p"], [None, None])
                self.assertNotIn("normalized", row)
        for winner in (0, 1):
            scored = self.score(both[1], winner)
            self.assertIn("c", scored[0])
            self.assertIn("c", scored[-1])
            for g in scored[1:-1]:
                self.assertTrue(g["id"])
                self.assertEqual(g["reason"], g["withheld"])
                self.assertFalse({"c","k","mid"}.intersection(g))
