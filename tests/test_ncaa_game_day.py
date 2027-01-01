"""Saved reader regression for an ordinary dated import without date_proof."""
import hashlib
import json
from datetime import datetime
from unittest.mock import patch

import ncaa_view
import saved_reader
from tests.test_saved_reader import ReaderFixture


class GameDayIdentity(ReaderFixture):
    day = "2027-01-01"
    now = datetime.fromisoformat("2027-01-01T16:00:00Z")

    def setUp(self):
        super().setUp()
        self.root = self.base / "saved"
        pilot = self.root / "NCAA-pilot-202612"
        self.run = pilot / "archive" / ("20270101T150000Z-" + "f"*32)
        self.run.mkdir(parents=True)
        self.csv = pilot / "collector/ncaa_teams_2026_27.csv"
        self.csv.parent.mkdir()
        self.lines = ["espn_id,program_id,location,display_name,espn_code,conference"]
        self.games, self.events = [], []
        for i in range(13):
            teams = []
            event = dict(id=str(100+i), schedule="schedule-"+self.day, neutral=False,
                         tip="2027-01-01T20:00:00Z", observed="2027-01-01T15:01:00Z",
                         state="pre", status="STATUS_SCHEDULED", book="unmatched")
            for j, side in enumerate(("away", "home")):
                n = 9000+i*2+j
                tid = title = location = side+str(i)
                program = f"MBB-{n:04d}"
                if n == 9000:
                    tid, title, location, n, program = "illinoischicago", "Illinois-Chicago", "UIC", 82, "MBB-0041"
                elif n == 9001:
                    tid, title, location = "belmont", "Belmont", "Belmont"
                teams.append([side, tid, title])
                event[side] = dict(id=str(n), program_id=program, location=location, name=location+" Team")
                self.lines.append(f"{n},{program},{location},{location} Team,T{n},League")
            self.games.append(dict(position=i+1, teams=teams, neutral=False,
                                   cells=["A","80","60%","B","78","40%","-2","158"]))
            self.events.append(event)
        self.url = "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard?dates=20270101&groups=50&limit=500"

    def save(self):
        def write(path, data):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data))
        session = self.day+"-1234567890"
        store = self.root / "COOPER/imports"
        stamp = "2027-01-01T15:05:00Z"
        digest = "a"*64
        write(store.parent/"status.json", dict(day=self.day, status="saved_locally"))
        write(store/"status.json", dict(sessions={session:dict(status="ranges_complete", games=13, issues=[])}))
        page = dict(start=1, end=13, terminal=True, games=self.games, filters=[["Conference",""],["Date",self.day]])
        write(store/session/"latest.json", dict(session=session, authority="diagnostic only", parser=2,
              status="ranges_complete", issues=[], missing=[], files={"page":digest}, scanned=stamp,
              receipts={digest:dict(sha256=digest, original="page", received=stamp)}, pages=[page], unique_games=13))
        self.csv.write_text("\n".join(self.lines))
        write(self.run/"schedule-2027-01-01.json", dict(url=self.url, status=200, received=self.events[0]["observed"]))
        write(self.run/"report.json", dict(version="ncaa-pilot-3", authority="none", issues=[],
              finished="2027-01-01T15:02:00Z", days={self.day:len(self.events)}, games=self.events,
              registry_sha256=hashlib.sha256(self.csv.read_bytes()).hexdigest()))

    def test_default_pregame(self):
        self.save()
        self.file.write_text(json.dumps(dict(self.paths, port=0, ncaa=str(self.root))))
        self.config = saved_reader.Config.load(self.file)
        self.start()
        with patch("ncaa_view.datetime", wraps=datetime) as clock:
            clock.now.return_value = self.now
            for path, label in [("/ncaa", "Illinois-Chicago"), ("/ncaa?date="+self.day, "UIC")]:
                self.games[0]["teams"][0][2] = label
                self.save()
                status, body = self.request(path)
                self.assertEqual(status, 200)
                rows = json.loads(body.split(b"const S=",1)[1].split(b",D=S.rows;",1)[0])["rows"]
                self.assertEqual(sum(r["status"]=="pre" for r in rows), 13)
                self.assertEqual((rows[0]["a"], rows[0]["id"]), (label, "100"))
                self.assertIn(b"const initial=pre?'pre':'all'", body)

    def first(self):
        self.save()
        return ncaa_view.snapshot(self.root, self.day, self.now)["rows"][0]

    def test_identity_is_required(self):
        away = self.events[0]["away"]
        for field, wrong in [("id","83"), ("program_id","WBB-0041"), ("name","Different")]:
            with patch.dict(away, {field:wrong}):
                self.assertEqual(self.first()["id"], "")
        for field, wrong in [("neutral",True), ("tip","2027-01-02T20:00:00Z")]:
            with patch.dict(self.events[0], {field:wrong}):
                self.assertEqual(self.first()["id"], "")
        self.games[0]["teams"][0][1] = "different"
        self.assertEqual(self.first()["id"], "")
        self.games[0]["teams"][0][2] = "UIC"
        self.assertEqual(self.first()["id"], "")
        self.games[0]["teams"][0][1] = "illinoischicago"
        self.url = self.url.replace("/mens-", "/womens-")
        self.assertEqual(self.first()["id"], "")

    def test_missing_and_duplicate_registry(self):
        line = self.lines.pop(1)
        self.assertEqual(self.first()["id"], "")
        self.lines.extend([line, line])
        self.assertEqual(self.first()["id"], "")
        self.lines[-1] = "83,MBB-0042,UIC,UIC Team,ALT,League"
        self.assertEqual(self.first()["id"], "")

    def test_reversed_and_repeated_events(self):
        event = self.events[0]
        event["away"], event["home"] = event["home"], event["away"]
        self.assertEqual(self.first()["id"], "")
        self.events.append(dict(event, id="999", away=event["home"], home=event["away"]))
        self.assertEqual(self.first()["id"], "")

    def test_at_tip_is_earlier(self):
        self.events[0].update(tip="2027-01-01T15:05:00Z", book="observed", match="exact")
        row = self.first()
        self.assertEqual((row["id"], row["status"]), ("100", "earlier"))
        self.assertNotIn("bid", row)

    def test_absent_or_ambiguous_provider_binding(self):
        read = ncaa_view.read
        for duplicate in (False, True):
            def altered(path):
                data = read(path)
                if path.name=="cooper_names.json":
                    row, = [a for a in data if a["tid"]=="illinoischicago"]
                    if duplicate:
                        data.append(row)
                    else:
                        data.remove(row)
                return data
            with patch.object(ncaa_view, "read", side_effect=altered):
                self.assertEqual(self.first()["id"], "")

    def test_advance_still_requires_original_title_and_tip(self):
        self.save()
        teams = ncaa_view.current_teams(self.csv.parent.parent)
        event, game = self.events[0], self.games[0]
        game.update(received="2027-01-01T15:05:00Z", precision=1)
        prior = dict(event)
        report = dict(games=[prior], days={self.day:1}, blocked_schedules=[], issues=[])
        run = (self.now.replace(hour=15), self.now.replace(hour=15, minute=2), report)
        def links():
            return ncaa_view.advance_links(None, self.day, self.now, [event], teams, [game])
        with patch.object(ncaa_view, "latest_run", return_value=run):
            self.assertEqual(list(links()), ["100"])
            with patch.dict(prior, tip="2027-01-01T21:00:00Z"):
                self.assertEqual(links(), {})
            game["teams"][0][2] = "UIC"
            self.assertEqual(links(), {})
