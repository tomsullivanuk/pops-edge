"""Diagnostic NCAA pilot. Caller supplies a transport and isolated archive."""
import kalshi_client
from ncaa_aliases import Registry
import os
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import time
from http.client import HTTPException
from urllib.parse import urlencode
from uuid import uuid4
from zoneinfo import ZoneInfo


EAST = ZoneInfo("America/New_York")
SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard"
API = "https://external-api.kalshi.com/trade-api/v2/markets"
SERIES = "KXNCAAMBGAME"
VERSION = "ncaa-pilot-3"


def utc():
    return datetime.now(timezone.utc)


def instant(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("naive timestamp")
    return result.astimezone(timezone.utc)


def write(path, obj):
    with path.open("x", encoding="utf8") as out:
        json.dump(obj, out, sort_keys=True, allow_nan=False, indent=2)
        out.write("\n")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique_keys(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def preserve(folder, name, data):
    folder.mkdir(exist_ok=True)
    require(not folder.is_symlink(), "unexpected archive link")
    path = folder / name
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp.write(data)
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            pass
        finally:
            Path(tmp.name).unlink()
    require(not path.is_symlink() and path.read_bytes() == data, "archive conflict")


def review_teams(games):
    pending = {}
    for game in games:
        for side in ("away", "home"):
            team = game[side]
            if team["division"] in ("unknown", "conflict"):
                row = {k: team[k] for k in ("id", "name", "location", "division")}
                pending[json.dumps(row, sort_keys=True)] = row
    return [pending[k] for k in sorted(pending)]


class Capture:
    def __init__(self, root, transport, clock, registry_bytes, recovery=None):
        registry = Registry(bytes(registry_bytes))
        self.registry, self.recovery = registry, recovery
        self.get, self.clock = transport, clock
        self.start = clock()
        self.folder = root / (self.start.strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex)
        self.folder.mkdir(parents=True)
        self.retry_budget = 3
        self.issues = []
        preserve(root / "registries", registry.digest + ".csv", registry.raw)
        write(self.folder / "start.json", dict(version=VERSION, registry_sha256=registry.digest, started=self.start.isoformat(),
                                              authority="none", cooper="unconfigured"))

    def read(self, key, url, deadline=None):
        start = self.clock()
        meta = dict(url=url, started=start.isoformat())
        try:
            recovery = self.recovery
            ticket=None
            for attempt in range(2):
                error=None
                try:
                    with kalshi_client.observation(self.folder.name, deadline.timestamp() if deadline else None,attempt):
                        status, raw = self.get(url)
                        if url.startswith(API):
                            require(len(raw) <= 8*1024*1024, "Oversized Kalshi response")
                except Exception as exc:
                    status,raw,error=None,b"",exc
                if recovery is not None:
                    recovery.finish(ticket,'HTTP 200' if status==200 else 'Failed')
                if recovery is None or attempt or not self.retry_budget or not recovery.eligible(status,error) or not recovery.enabled():
                    if error:raise error
                    break
                failed=self.clock()
                require(failed>=start>=self.start,"clock moved backwards")
                if deadline and (deadline-failed).total_seconds()<=15:
                    if error:raise error
                    break
                action='ESPN schedule' if key.startswith('schedule-') else 'NCAA market read'
                ticket=recovery.reserve(action,str(status or type(error).__name__))
                if not ticket:
                    if error:raise error
                    break
                history=self.folder/'retries'
                history.mkdir(exist_ok=True)
                with (history/(key+'.raw')).open('xb') as out:out.write(raw)
                write(history/(key+'.json'),dict(meta,status=status,failed=failed.isoformat(),
                      error=type(error).__name__ if error else f'HTTP {status}',sha256=hashlib.sha256(raw).hexdigest()))
                self.retry_budget-=1
                recovery.time.sleep(2)
                again=self.clock()
                if not recovery.enabled() or again<failed or (deadline and again>=deadline):
                    recovery.finish(ticket,'Skipped')
                    meta['local_hold']='Retry cancelled'
                    raise ValueError('Retry cancelled')
                start=again
                meta=dict(url=url,started=start.isoformat(),retry=True)
            end = self.clock()
            meta.update(status=status, received=end.isoformat(),
                        sha256=hashlib.sha256(raw).hexdigest())
            with (self.folder / (key + ".raw")).open("xb") as out:
                out.write(raw)
            require(end >= start >= self.start, "clock moved backwards")
            require(status == 200, f"HTTP {status}")
            obj = json.loads(raw, object_pairs_hook=unique_keys)
            require(isinstance(obj, dict), "expected JSON object")
            return obj, end
        except Exception as exc:
            if isinstance(exc, kalshi_client.LocalHold):
                meta["local_hold"] = str(exc)
            meta.update(failed=self.clock().isoformat(), error=str(exc))
            raise
        finally:
            write(self.folder / (key + ".json"), meta)

    def issue(self, source, exc):
        self.issues.append(dict(source=source, reason=f"{type(exc).__name__}: {exc}"))


def text(value):
    require(isinstance(value, str) and value.strip(), "missing text")
    return value.strip()


def parse_game(event, day, registry):
    comp, = event["competitions"]
    require(isinstance(comp, dict), "invalid competition")
    tip = instant(comp["date"])
    require(tip.astimezone(EAST).date() == day, "date outside requested Eastern day")
    sides = comp["competitors"]
    require(len(sides) == 2 and {s["homeAway"] for s in sides} == {"home", "away"},
            "invalid sides")
    status = comp["status"]["type"]
    game = dict(id=text(event["id"]), tip=tip.isoformat(), neutral=comp.get("neutralSite"),
                status=text(status["name"]), state=text(status["state"]))
    for side in sides:
        team = side["team"]
        game[side["homeAway"]] = dict(id=text(team["id"]), name=text(team["displayName"]),
                                      location=team.get("location"), score=side.get("score"))
        attach_identity(game[side["homeAway"]], registry)
    require(game["home"]["id"] != game["away"]["id"], "duplicate team")
    require(game["state"] in ("pre", "in", "post"), "unknown state")
    if game["status"] == "STATUS_SCHEDULED":
        require(game["state"] == "pre" and status["completed"] is False, "invalid pregame")
    if game["status"] == "STATUS_FINAL":
        require(status["completed"] is True and game["state"] == "post", "inconsistent final")
        scores = [game[k]["score"] for k in ("home", "away")]
        require(all(re.fullmatch(r"[0-9]+", str(v)) for v in scores), "invalid final")
        h, a = map(int, scores)
        require(h != a, "tied final")
        game["winner_id"] = game["home" if h > a else "away"]["id"]
    return game


def schedule(run, day):
    key = "schedule-" + day.isoformat()
    data, at = run.read(key, SCOREBOARD + "?" + urlencode(
        dict(dates=day.strftime("%Y%m%d"), groups=50, limit=500)))
    events = data["events"]
    if "count" in data:
        require(data["count"] == len(events), "schedule count mismatch")
    require(isinstance(events, list) and len(events) < 500, "invalid or capped schedule")
    result = []
    for i, event in enumerate(events):
        try:
            game = parse_game(event, day, run.registry)
            if "winner_id" in game:
                require(instant(game["tip"]) < at, "final before scheduled tip")
            game.update(schedule=key, observed=at.isoformat())
            result.append(game)
        except BAD as exc:
            run.issue(f"{key}[{i}]", exc)
    return result


def catalog(run):
    markets, cursors, cursor = {}, set(), ""
    for page in range(20):
        key = f"markets-{page}"
        data, at = run.read(key, API + "?" + urlencode(dict(
            series_ticker=SERIES, status="open", limit=1000, cursor=cursor)))
        require(isinstance(data["markets"], list) and len(data["markets"]) <= 1000, "invalid markets")
        for market in data["markets"]:
            ticker, event = market["ticker"], market["event_ticker"]
            require(re.fullmatch(SERIES + r"-[0-9]{2}[A-Z]{3}[0-9]{2}[A-Z0-9]+(?:-[A-Z0-9]+)*", event)
                    and ticker.startswith(event + "-") and re.fullmatch("[A-Z0-9]+(?:-[A-Z0-9]+)*", ticker[len(event)+1:])
                    and ticker not in markets, "unexpected or duplicate ticker")
            markets[ticker] = dict(event=event, team=text(market["yes_sub_title"]),
                                   one_sided=one_sided(market), status=text(market["status"]), page=key, at=at.isoformat())
        cursor = data["cursor"]
        require(isinstance(cursor, str) and cursor not in cursors, "bad or repeated cursor")
        if not cursor:
            return markets
        cursors.add(cursor)
    raise ValueError("catalog page limit")


def attach_identity(team, registry):
    division = registry.identify(team)
    team["division"] = division
    team["program_id"] = (registry.teams[team["id"]]["program_id"]
                          if division in ("D1", "outside_D1") else None)


def labels(team):
    return {v.strip().casefold() for v in (team["name"], team["location"])
            if isinstance(v, str) and v.strip()}


def team_match(team, ticker, market, owners, registry):
    label = market["team"].strip().casefold()
    alias = registry.aliases.get(team["id"])
    exact = label in labels(team)
    if not exact and not (alias and alias[1].casefold() == label):
        return None
    if owners[label] and owners[label] != {team["id"]}:
        return "conflict"
    if alias:
        location, spelling, suffix = alias
        if team.get("location") != location or ticker != market["event"] + "-" + suffix:
            return "conflict"
    return "exact" if exact else "alias"


def candidates(games, markets, registry):
    groups = defaultdict(list)
    owners = defaultdict(set)
    for team_id, team in registry.teams.items():
        for name in (team["location"], team["display_name"]):
            owners[name.casefold()].add(team_id)
    for team_id, (location, spelling, _) in registry.aliases.items():
        for name in (location, spelling):
            owners[name.casefold()].add(team_id)
    for ticker, market in markets.items():
        groups[market["event"]].append(ticker)
    links, uses, repeats = defaultdict(list), defaultdict(set), defaultdict(int)
    for game in games:
        for side in ("home", "away"):
            attach_identity(game[side], registry)
        for key in ("candidate_home_yes", "match", "alias_sides", "match_reason"):
            game.pop(key, None)
        day = instant(game["tip"]).astimezone(EAST).strftime("%y%b%d").upper()
        pair_id = (day, frozenset(game[k]["id"] for k in ("home", "away")))
        repeats[pair_id] += 1
        for event, pair in groups.items():
            if len(pair) != 2 or not event.startswith(SERIES + "-" + day):
                continue
            for home, away in (pair, pair[::-1]):
                methods = {side: team_match(game[side], t, markets[t], owners, registry)
                           for side, t in (("home", home), ("away", away))}
                if all(methods.values()):
                    links[game["id"]].append((home, methods, pair_id))
                    uses[event].add(game["id"])
    for game in games:
        divisions = {game[s]["division"] for s in ("home", "away")}
        if "conflict" in divisions or "unknown" in divisions:
            game.update(match="ambiguous" if "conflict" in divisions else "unmatched",
                        match_reason="identity_conflict" if "conflict" in divisions
                        else "unregistered_team")
            continue
        found = links[game["id"]]
        if not found:
            game.update(match="unmatched", match_reason="no_complete_pair")
            continue
        home, methods, pair_id = found[0]
        if len(found) != 1 or len(uses[markets[home]["event"]]) != 1 or repeats[pair_id] != 1:
            game.update(match="ambiguous", match_reason="nonunique_pair")
        elif "conflict" in methods.values():
            game.update(match="ambiguous", match_reason="identity_conflict")
        else:
            sides = [side for side, method in methods.items() if method == "alias"]
            game.update(candidate_home_yes=home, match="alias" if sides else "exact",
                        alias_sides=sides)


def quote(data, ticker):
    for field in ("ticker", "market_ticker"):
        require(field not in data or data[field] == ticker, "wrong book")
    book = data["orderbook_fp"]
    best = []
    for side in ("yes_dollars", "no_dollars"):
        levels = book[side]
        require(isinstance(levels, list), "malformed book")
        if not levels:
            continue
        prices = {}
        for pair in levels:
            require(isinstance(pair, list) and len(pair) == 2, "malformed level")
            price, size = (Decimal(text(item)) for item in pair)
            require(price.is_finite() and size.is_finite() and 0 < price < 1
                    and size > 0 and price not in prices, "invalid price or size")
            prices[price] = size
        best.append(max(prices))
    require(len(best) == 2, "missing resting bids")
    bid, ask = best[0], 1 - best[1]
    require(bid < ask, "locked or crossed book")
    return dict(bid=str(bid), ask=str(ask))


BAD = (ValueError, KeyError, TypeError, AttributeError, InvalidOperation, OSError, OverflowError, HTTPException)


# The catalog is a hint to resume polling, never a substitute for a book.
def one_sided(market):
    try:
        bids = [Decimal(text(market[k])) for k in ("yes_bid_dollars", "no_bid_dollars")]
        return all(v.is_finite() and 0 <= v <= 1 for v in bids) and min(bids) == 0
    except BAD:
        return False


def previous_checks(root, now, registry):
    # A missed hour, incomplete run or registry change resets the policy.
    try:
        hour = (now - timedelta(hours=1)).strftime("%Y%m%dT%H")
        folders = list(root.glob(hour + "*"))
        if len(folders) != 1 or folders[0].is_symlink():
            return {}
        report = json.loads((folders[0] / "report.json").read_bytes())
        if report["registry_sha256"] != registry.digest or instant(report["finished"]) > now:
            return {}
        return {g["candidate_home_yes"]: g for g in report["games"] if "empty_checks" in g}
    except BAD:
        return {}


def prior_empty(previous, game, now):
    try:
        if (previous["book"] in ("failed", "deferred") and
                all(previous[k] == game[k] for k in ("id", "tip", "candidate_home_yes")) and
                all(previous[k]["id"] == game[k]["id"] for k in ("home", "away")) and
                previous["empty_checks"] in (1, 2) and
                instant(previous["empty_hour"]) <= now):
            return previous["empty_checks"]
    except BAD:
        pass
    return 0


def defer_book(game, previous, thin, now, hours=6):
    prior = prior_empty(previous, game, now)
    slot = now.replace(minute=0, second=0, microsecond=0)
    if (thin and prior == 2 and instant(game["tip"]) > now + timedelta(hours=48)
            and slot < instant(previous["empty_hour"]) + timedelta(hours=hours)):
        game.update(book="deferred", empty_checks=2, empty_hour=previous["empty_hour"],
                    reason="Two checks without resting bids and a one-sided catalog")
        return True
    return False


def mark_empty(game, previous, now):
    game.update(empty_checks=min(2, prior_empty(previous, game, now) + 1),
                empty_hour=now.replace(minute=0, second=0, microsecond=0).isoformat())


def collect(root, transport, *, registry_bytes, clock=utc, pause=time.sleep, recovery=None):
    run = Capture(root, transport, clock, registry_bytes, recovery)
    registry = run.registry
    checks = previous_checks(root, run.start, registry)
    today = run.start.astimezone(EAST).date()
    games, markets = [], {}
    days = {}
    # Retain the existing three-date validation group. Additional Eastern
    # dates are independent because matching requires exact tip and ticker dates.
    blocked = set()
    core = set()
    for offset in (0, 1, -1, 2, 3, 4, 5, 6):
        issue_count = len(run.issues)
        day = today + timedelta(days=offset)
        try:
            batch = schedule(run, day)
            days[day.isoformat()] = len(batch)
            games.extend(batch)
        except BAD as exc:
            days[day.isoformat()] = None
            run.issue(str(day), exc)
        key = "schedule-" + day.isoformat()
        if offset <= 1:
            core.add(key)
        if len(run.issues) != issue_count:
            blocked.add(key)
    identities = defaultdict(list)
    for game in games:
        identities[game["id"]].append(game["schedule"])
    duplicates = [keys for keys in identities.values() if len(keys) > 1]
    if duplicates:
        for keys in duplicates:
            blocked.update(keys)
        run.issue("schedule", ValueError("duplicate event identity"))
    if blocked & core:
        blocked.update(core)
    try:
        markets = catalog(run)
        candidates([g for g in games if g["schedule"] not in blocked], markets, registry)
    except BAD as exc:
        run.issue("catalog", exc)
    for game in sorted(games, key=lambda item: (item["tip"], item["id"])):
        ticker = game.get("candidate_home_yes")
        previous = checks.get(ticker, {})
        tip = instant(game["tip"])
        if game["state"] != "pre" or game["status"] != "STATUS_SCHEDULED":
            game["book"] = "not_scheduled"
        elif tip <= clock():
            game["book"] = "start_passed"
        elif not ticker:
            game["book"] = game.get("match", "source_incomplete")
        elif markets[ticker]["status"] != "active":
            game["book"] = "inactive"
        elif defer_book(game, previous, markets[ticker]["one_sided"], clock()):
            continue
        else:
            try:
                pause(0.25)
                require(clock() < tip, "start passed before request")
                data, received = run.read(ticker, f"{API}/{ticker}/orderbook?depth=100", tip)
                require(received < tip, "response at or after scheduled start")
                game.update(book="observed", received=received.isoformat(), **quote(data, ticker))
            except BAD as exc:
                game["book"] = "failed"
                if type(exc) is ValueError and str(exc) == "missing resting bids":
                    mark_empty(game, previous, run.start)
                run.issue(ticker, exc)
    counts = defaultdict(int)
    for game in games:
        counts[game["book"]] += 1
    review = review_teams(games)
    for row in review:
        data = json.dumps(row, sort_keys=True).encode()
        try:
            preserve(root / "team-review", hashlib.sha256(data).hexdigest()+".json", data)
        except (OSError, ValueError) as exc:
            run.issue("team-review", exc)
    result = dict(polling="thin-book-6h-v1", team_review=review, version=VERSION, registry_sha256=registry.digest, authority="none", forward_days_including_today=7, blocked_schedules=sorted(blocked), days=days, games=games, markets=markets,
                  counts=dict(counts), issues=run.issues, finished=clock().isoformat())
    write(run.folder / "report.json", result)
    return run.folder, result


def report_status(root, start, end, now):
    """Only active pilot hours through the previous completed UTC hour."""
    hours = {}
    cursor = start
    while cursor < min(end, now.replace(minute=0, second=0, microsecond=0)):
        hours[cursor.isoformat()] = ["missed"]
        cursor += timedelta(hours=1)
    for path in sorted(root.glob("*/start.json")):
        slot = instant(json.loads(path.read_text())["started"]).replace(
            minute=0, second=0, microsecond=0).isoformat()
        if slot not in hours:
            continue
        if hours[slot] == ["missed"]:
            hours[slot] = []
        report = path.parent / "report.json"
        if not report.exists():
            hours[slot].append("unfinished")
            continue
        try:
            data = json.loads(report.read_text())
        except json.JSONDecodeError:
            hours[slot].append("unreadable report")
            continue
        hours[slot].append(dict(run=path.parent.name, counts=data["counts"],
                                issues=len(data["issues"]), days=data["days"]))
    return hours
