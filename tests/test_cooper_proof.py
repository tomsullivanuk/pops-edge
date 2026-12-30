"""Synthetic game-day evidence. No provider or local installation required."""
from datetime import datetime, timedelta
from email.mime.text import MIMEText
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cooper_proof as proof
from cooper_archive import read_page
from tests.test_cooper_archive import table


class DateProof(unittest.TestCase):
    day = "2026-12-23"
    when = datetime.fromisoformat("2026-12-23T14:00:00+00:00")

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        archive = root / "NCAA-pilot-202612/archive"
        self.run = archive / ("20261223T130500Z-" + "a"*32)
        self.run.mkdir(parents=True)
        self.root = root / "COOPER"
        self.attempt = self.root / "attempts" / self.day
        self.attempt.mkdir(parents=True)
        self.session = self.day + "-abc123abcd"
        registry = b"espn_id,program_id,location,display_name\n1,p1,A,A\n2,p2,B,B\n3,p3,C,C\n4,p4,D,D\n"
        digest = proof.sha(registry)
        (archive / "registries").mkdir()
        (archive / "registries" / (digest + ".csv")).write_bytes(registry)
        self.earlier = (self.when - timedelta(minutes=54)).isoformat()
        (self.run / "start.json").write_text(json.dumps(dict(
            version="ncaa-pilot-3", authority="none", registry_sha256=digest, started=self.earlier)))
        self.events = [self.event("1", "AB"), self.event("2", "CD")]
        self.write_schedule()
        html = table(1, 1, True)["WebMainResource"]["WebResourceData"].decode()
        data = MIMEText(html, "html", "utf-8").as_bytes()
        self.page, _ = read_page(data, ".mhtml")
        game = self.page["games"][0]
        self.games = [game]
        stamp = self.when.isoformat()
        item = dict(file=f"COOPER-{self.day}-01.mhtml", selected_date=self.day,
                    started=stamp, received=stamp, rows=1, positions="1-1", terminal=True,
                    sha256=proof.sha(data), live=dict(day=self.day, conference="",
                    default_date="2026-12-22", ids=[[t[1] for t in game["teams"]]],
                    rows=[list(game["cells"])]))
        (self.attempt / item["file"]).write_bytes(data)
        self.manifest = dict(day=self.day, session=self.session, retry=0,
                             authority="diagnostic only", status="saved_locally",
                             started=stamp, finished=stamp, games=1, pages=[item])

    def event(self, eid, names):
        stamp = (self.when + timedelta(hours=5)).isoformat()
        sides = [dict(homeAway=side, team=dict(id=str(ord(n)-64), location=n, displayName=n))
                 for side, n in zip(("away", "home"), names)]
        return dict(id=eid, date=stamp, competitions=[
            dict(date=stamp, neutralSite=False, competitors=sides)])

    def write_schedule(self, query="dates=20261223", count=None):
        path = self.run / ("schedule-" + self.day)
        data = json.dumps(dict(events=self.events, count=len(self.events) if count is None else count)).encode()
        path.with_suffix(".raw").write_bytes(data)
        path.with_suffix(".json").write_text(json.dumps(dict(
            status=200, started=self.earlier, received=self.earlier,
            url="https://schedule.invalid/?" + query, sha256=proof.sha(data))))

    def verify(self):
        (self.attempt / "result.json").write_text(json.dumps(self.manifest))
        return proof.verify(self.root, self.session, self.manifest, [self.page], self.when)

    def test_proven_gap_and_exact_slate_compatibility(self):
        result = self.verify()
        self.assertEqual(result["schedule_count"], 2)
        self.assertEqual([x["event"] for x in result["links"]], ["1"])
        self.assertEqual(result["coverage_gaps"], [dict(event="2", ids=["3", "4"],
                         locations=["C", "D"], neutral=False, reason="no_cooper_matchup")])
        with self.assertRaises(ValueError):
            proof.schedule(self.root, self.day, self.when, self.games)
        self.events.pop()
        self.write_schedule()
        self.assertEqual(set(self.verify()), {"session", "source", "hashes", "selected",
                                              "run", "schedule", "registry", "links"})

    def test_live_selection_and_archive_provenance(self):
        item = self.manifest["pages"][0]
        for key, value in (("day", "2026-12-22"), ("ids", [["x", "y"]]), ("rows", [[]])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                old = item["live"][key]
                item["live"][key] = value
                self.verify()
            item["live"][key] = old
        (self.attempt / item["file"]).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.verify()

    def test_schedule_integrity(self):
        for query in ("dates=202612230", "otherdates=20261223", "dates=20261223&dates="):
            self.write_schedule(query)
            with self.assertRaises(ValueError):
                self.verify()
        self.write_schedule(count=1)
        with self.assertRaises(ValueError):
            self.verify()
        for other in (self.event("1", "CD"), self.event("2", "AB"), self.event("2", "BA"),
                      dict(self.event("2", "CD"), date=self.earlier)):
            self.events[1] = other
            self.write_schedule()
            with self.assertRaises(ValueError):
                self.verify()

    def test_stale_schedule_and_short_nonterminal_page(self):
        self.verify()
        with self.assertRaises(ValueError):
            proof.schedule(self.root, self.day, self.when + timedelta(minutes=21),
                           self.games, live_proven=True)
        self.page["terminal"] = self.manifest["pages"][0]["terminal"] = False
        with self.assertRaises(ValueError):
            self.verify()
