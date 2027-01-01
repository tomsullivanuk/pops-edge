"""ELWAY regular-season shadow only. No import, forecast store or market calls."""
import fcntl
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

import openpyxl
from nfl_excel_import import parse

URL = "https://www.natesilver.net/p/2026-elway-nfl-ratings-projections-playoff-odds"
TITLE = "ELWAY future game projections"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def select_table(page,read):
    """Use an already-open page supplied by the caller. No login or navigation."""
    require(page.url.split("?")[0] == URL, "check subscriber access")
    page.get_by_text("Projected game odds, totals, and point spreads",
                     exact=False).first.scroll_into_view_if_needed()
    for _ in range(40):
        matches = [f for f in page.frames if f != page.main_frame
                   and f.get_by_text(TITLE, exact=True).count()]
        if matches:
            break
        page.wait_for_timeout(300)
    require(len(matches) == 1, "missing or ambiguous projections frame")
    frame = matches[0]
    selector = frame.locator("select")
    selector.select_option(label="All weeks")
    page.wait_for_timeout(700)
    return read(page, frame)


def now():
    return datetime.now(timezone.utc).isoformat()


def read_page(page, frame):
    def sample():
        return frame.locator("body").evaluate("""body => ({
          text: body.innerText,
          selection: body.querySelector('select').selectedOptions[0].textContent.trim(),
          weeks: Array.from(body.querySelectorAll('select option'), o=>o.textContent.trim()),
          table: Array.from(body.querySelectorAll('tr'),
            r=>Array.from(r.cells,c=>c.textContent.trim()))
        })""")
    first = sample()
    html = frame.content()
    page.wait_for_timeout(500)
    require(first == sample(), "unstable projections")
    return dict(first, observed=now(), url=URL, html=html)


HEAD = ["Wk", "Home", "Avg.", "Win", "Away", "Avg.", "Win", "Home", "Total"]
LABELS = ["WkWk", "Home", "Avg.pts.", "Winprob.", "Away", "Avg.pts.",
          "Winprob.", "Homespread", "Total(O/U)"]


def number(value):
    value = value.replace("−", "-")
    require(re.fullmatch(r"[+-]?\d{1,4}(?:\.\d)?", value), "unexpected numeric value")
    return float(value)


def probability(value):
    require(value.endswith("%"), "missing percentage")
    number(value[:-1])
    return float(Decimal(value[:-1]) / 100)


def workbook(snapshot):
    lines = [line.strip() for line in snapshot["text"].splitlines()]
    def single(pattern):
        found = [line for line in lines if re.fullmatch(pattern, line)]
        require(len(found) == 1, "missing or ambiguous " + pattern)
        return found[0]

    single(TITLE)
    require(snapshot["url"] == URL and snapshot["selection"] == "All weeks",
            "wrong page or filter")
    table = snapshot["table"]
    require(table and [re.sub(r"\s", "", x) for x in table[0]] == LABELS,
            "unexpected columns")
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append([None])
    sheet.append([TITLE])
    sheet.append([single("Projected scores.*every 2026 regular-season game.*")])
    sheet.append(["".join(snapshot["weeks"])])
    sheet.append([single(r"\d+ games")])
    sheet.append(HEAD)
    sheet.append([None, None, "pts.", "prob.", None, "pts.", "prob.", "spread", "(O/U)"])
    for week, home, hp, hw, away, ap, aw, spread, total in table[1:]:
        sheet.append([week, home, number(hp), probability(hw), away, number(ap),
                      probability(aw), "PK" if spread == "PK" else number(spread), number(total)])
    sheet.append([single("Note:.*")])
    sheet.append([single("Updated .*")])
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def convert(snapshot):
    result = parse(workbook(snapshot))
    require(snapshot["weeks"] == ["All weeks"] + [f"Week {w}" for w in result["weeks"]],
            "incomplete week selection")
    at = datetime.fromisoformat(result["updated_at"])
    require(at.year in (2026, 2027) and at <= datetime.fromisoformat(snapshot["observed"])
            and at.astimezone(ZoneInfo("America/New_York")).utcoffset() == at.utcoffset(),
            "invalid publication time")
    return result


def schedule(data):
    import nfl_schedule
    saved = json.loads((data / "periodic-v1/state.json").read_text())
    games = []
    for w in (16, 17, 18):
        ref = saved["weeks"][str(w)]
        name = ref["source"]
        require(Path(name).name == name, "bad schedule path")
        replay = nfl_schedule.replay(data / "schedules" / name)
        require(replay["raw_sha256"] == ref["digest"] and len(replay["rows"]) == 16
                and all(g["week"] == w and g["season"] == 2026 for g in replay["rows"]),
                "schedule mismatch")
        games.extend(replay["rows"])
    return games


def key(row):
    return row["week"], row["home"], row["away"]


def normalized(result):
    return {key(row): {k: v for k, v in row.items() if k != "excel_row"}
            for row in result["rows"]}


def compare(snapshot, games, baseline):
    result = convert(snapshot)
    observed = datetime.fromisoformat(snapshot["observed"])
    current = normalized(result)
    known = {key(game): game for game in games}
    started = {k for k, g in known.items() if g["kickoff"]
               and datetime.fromisoformat(g["kickoff"]) <= observed}
    tbd = {k for k, g in known.items() if not g["kickoff"]}
    require(current.keys() <= known.keys(), "unmatched game")
    require(not (known.keys() - started - current.keys()), "missing upcoming or TBD game")
    require(all(row["neutral"] == known[k]["neutral"] for k, row in current.items()),
            "neutral venue mismatch")
    require(baseline["season"] == result["season"], "wrong baseline season")
    old = normalized(baseline)
    changed = {k for k in current if k in old and current[k] != old[k]}
    added = current.keys() - old.keys()
    removed = old.keys() - current.keys()
    published = datetime.fromisoformat(result["updated_at"])
    previous = datetime.fromisoformat(baseline["updated_at"])
    require(published >= previous, "publisher time regressed")
    if published == previous:
        require(current == old, "different forecasts at same publication time")
        status = "unchanged"
    else:
        status = "revision" if changed or added or removed else "timestamp-only"
    return dict(status=status, published=result["updated_at"], observed=snapshot["observed"],
                games=len(current), started=len(started & current.keys()),
                tbd=len(tbd & current.keys()), changed=sorted(changed),
                added=sorted(added), removed=sorted(removed),
                future_changes=sorted((changed | added) - started - tbd),
                authority="shadow-only")


def save(path, obj):
    raw = json.dumps(obj, sort_keys=True).encode()
    partial = path.with_suffix(".partial")
    with partial.open("xb") as out:
        out.write(raw)
    os.link(partial, path)
    partial.unlink()
    return hashlib.sha256(raw).hexdigest()


def run(reference,*,support,data,capture):
    import uuid
    root = support / "ELWAY-shadow"
    root.mkdir(mode=0o700, exist_ok=True)
    require(not root.is_symlink() and not root.stat().st_mode & 0o077, "private directory required")
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        attempt = root / (now().replace(":", "-") + "-" + uuid.uuid4().hex)
        attempt.mkdir(mode=0o700)
        save(attempt / "started.json", dict(start=now(), url=URL, authority="shadow-only"))
        stage = "baseline"
        try:
            raw = reference.read_bytes()
            baseline = parse(raw)
            stage = "schedule"
            games = schedule(data)
            stage = "subscriber access or browser busy"
            snapshot = capture(read_page)
            stage = "archive"
            digest = save(attempt / "capture.json", dict(snapshot=snapshot, games=games))
            stage = "validation"
            report = compare(snapshot, games, baseline)
            report.update(capture_sha256=digest, baseline_sha256=hashlib.sha256(raw).hexdigest(),
                          baseline_published=baseline["updated_at"])
            stage = "previous comparison"
            for prior in sorted(root.glob("*/report.json"), reverse=True):
                previous = json.loads(prior.read_bytes())
                data = (prior.parent / "capture.json").read_bytes()
                require(hashlib.sha256(data).hexdigest() == previous["capture_sha256"],
                        "prior archive changed")
                old = convert(json.loads(data)["snapshot"])
                report["previous_capture"] = previous["capture_sha256"]
                report["since_previous"] = compare(snapshot, games, old)["status"]
                break
            stage = "report"
            report["finished"] = now()
            save(attempt / "report.json", report)
            return report
        except Exception as exc:
            save(attempt / "failed.json", dict(stage=stage, error=type(exc).__name__,
                 reason=str(exc)[:160] if isinstance(exc, ValueError) else "inspect run locally",
                 at=now(), authority="none"))
            raise
