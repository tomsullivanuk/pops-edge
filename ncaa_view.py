"""Read-only NCAA display. No provider requests, or publication."""
from contextlib import contextmanager
from decimal import Decimal
from cooper_archive import advance_pair, PairError
import csv
import hashlib
import html
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
BAD = (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError, OverflowError)


def check(condition):
    if not condition:
        raise ValueError("Invalid saved input")


def read(path):
    check(not path.is_symlink() and path.stat().st_size < 32000000)
    return json.loads(path.read_bytes())


def instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(dt.tzinfo is not None)
    return dt.astimezone(timezone.utc)


def clock(dt):
    return dt.astimezone(CT).strftime("%I:%M:%S %p").lstrip("0")


def key(name):
    if name == "West Virginia Tech":
        return "wvu tech"
    return name.removesuffix(" St.").casefold() + (" state" if name.endswith(" St.") else "")


def game_probabilities(cells, position, scoring):
    """Use the same decimal validation as the importer. Preserve raw display.
    Only numeric comparisons and scores use 100 * side / published total.
    Bounds and invalid pairs never supply a point estimate.
    """
    pair = [cells[2], cells[5]]
    try:
        advance_pair(pair, position)
    except PairError as exc:
        why = {"bad_percent": "Invalid percentage", "probability_range": "Percentage outside 0–100%",
               "probability_total": "Probability total outside rounding tolerance",
               "bound_total": "Bounds do not agree", "incompatible_bounds": "Incompatible bounds"}
        return dict(p=[None, None], withheld=why[str(exc)])
    if any(x.startswith(("<", ">")) for x in pair):
        return dict(p=pair if scoring else [x[:-1] for x in pair], bounded=True)
    values = [Decimal(x[:-1]) for x in pair]
    result = dict(p=[float(x) for x in values])
    total = sum(values)
    if total != 100:
        result["normalized"] = [float(x * 100 / total) for x in values]
    if total != 100 or any(f"{x:g}%" != raw for x, raw in zip(result["p"], pair)):
        result["published"] = pair
    return result


def imported(folder, day, summary, now, scoring=False, *, source_games=None):
    check(re.fullmatch(day + r"-[a-f0-9]{10}", folder.name) and not folder.is_symlink())
    r = read(folder / "latest.json")
    check(r["session"] == folder.name and r["authority"] == "diagnostic only"
          and r["parser"] == 2 and r["status"] == summary["status"] == "ranges_complete"
          and not (summary["issues"] or r["issues"] or r["missing"]))
    hashes = set(r["files"].values())
    check(len(hashes) == len(r["pages"]) and hashes == set(r["receipts"]))
    proof=r.get('date_proof')
    if proof is not None:
        check(isinstance(proof,dict) and proof)
        from cooper_proof import verify
        m=r['capture_manifest']
        check(verify(folder.parent.parent, folder.name,m,r['pages'],now)==proof and
              r['files']=={x['file']:x['sha256'] for x in m['pages']})
    dates = []
    for sha in hashes:
        receipt = r["receipts"][sha]
        check(re.fullmatch("[a-f0-9]{64}", sha) and receipt["sha256"] == sha
              and r["files"][receipt["original"]] == sha)
        if scoring or proof:
            raw=folder/(sha+'.bin')
            check(not raw.is_symlink() and hashlib.sha256(raw.read_bytes()).hexdigest()==sha)
            check(read(folder/(sha+'.json'))==receipt)
        dates.append(instant(receipt["received"]))
    received = max(dates)
    check(received <= instant(r["scanned"]) <= now and received.astimezone(CT).date().isoformat() == day)
    if proof:check(instant(m['finished'])<=min(dates))
    rows = []
    for i, page in enumerate(sorted(r["pages"], key=lambda p: p["start"])):
        check(page["start"] == len(rows)+1 and page["terminal"] is (i == len(hashes)-1)
              and (proof or sorted(page["filters"]) == [["Conference",""],["Date",day]]))
        for g in page["games"]:
            a, b = [t[2] for t in g["teams"]]
            if proof:
                # Use only the schedule identities already verified against this exact archive.
                a,b=proof['links'][len(rows)]['locations']
            elif source_games is not None and not scoring:
                source_games.append(g)
            c = g["cells"]
            check(len(c) == 8 and g["position"] == len(rows)+1 and a and b and key(a)!=key(b))
            probabilities = game_probabilities(c, g["position"], scoring)
            pts = [int(c[j]) for j in (1,4)]
            check(min(pts)>=0)
            row = dict(a=a, b=b, pts=pts, neutral=g["neutral"], id="", leagues=[], **probabilities)
            if not (scoring and row.get("bounded")):
                row.update(line=c[6], total=c[7], nd=any("Non-D1" in c[j] for j in (0,3)),
                           status="unknown", tip="", t=["—","—","24466b","526780"])
            rows.append(row)
        check(page["end"] == len(rows))
    check(len(rows) == len({tuple(sorted((key(g["a"]),key(g["b"])))) for g in rows})
          == r["unique_games"] == summary["games"])
    return received, rows, len(hashes)


def registry_for(pilot, digest, *, unique=False):
    check(re.fullmatch("[a-f0-9]{64}", digest))
    folder = pilot/"archive"/"registries"
    check(not folder.is_symlink())
    path = folder/(digest+".csv")
    check(not path.is_symlink())
    if not path.exists():
        path = pilot/"collector/ncaa_teams_2026_27.csv"
    check(not path.is_symlink())
    raw = path.read_bytes()
    check(hashlib.sha256(raw).hexdigest()==digest)
    rows = list(csv.DictReader(raw.decode().splitlines()))
    registry = {item["espn_id"]:item for item in rows}
    if unique:
        check(len(rows)==len(registry)==len({r["program_id"] for r in rows}))
    return registry


def selected_review(events, registry):
    pending = set()
    for event in events:
        for side in ("away","home"):
            t = event[side]
            row = registry.get(t["id"])
            if not row or (row["location"],row["display_name"]) != (t["location"],t["name"]):
                pending.add(t["location"] or t["name"])
    return ["Team registry review for this date · "+" · ".join(sorted(pending))] if pending else []


def current_teams(pilot):
    raw=(pilot/"collector/ncaa_teams_2026_27.csv").read_bytes()
    return {r["espn_id"]:r for r in csv.DictReader(raw.decode().splitlines())}


def latest_run(pilot, now):
    # Do not substitute an earlier, more favorable market snapshot.
    for folder in sorted((pilot/"archive").glob("20*Z-*"),reverse=True):
        if not re.fullmatch(r"\d{8}T\d{6}Z-[a-f0-9]{32}", folder.name):
            continue
        start=datetime.strptime(folder.name[:16],"%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        if start>now or not (folder/"report.json").is_file():
            continue
        check(not folder.is_symlink())
        r=read(folder/"report.json")
        end=instant(r["finished"])
        check(r["version"]=="ncaa-pilot-3" and r["authority"]=="none" and start<=end<=now)
        return start,end,r
    raise ValueError("No completed schedule")


def advance_time(at):
    return at.astimezone(CT).strftime("%b %d · %I:%M %p CT").replace("· 0","· ")


def advance_observation(root,day,now):
    """Find one structurally verified observation including any withheld rows. Never mix games from different captures."""
    from cooper_archive import verified_snapshot, advance_reason
    check(date.fromisoformat(day).isoformat()==day)
    attempts=root/'COOPER'/'attempts'
    check(not attempts.is_symlink() and not attempts.parent.is_symlink())
    today=now.astimezone(CT).date().isoformat()
    warning=None
    for base in sorted(attempts.glob('????-??-??'), reverse=True):
        observed=base.name
        if observed>today or observed>=day:
            continue
        check(not base.is_symlink() and date.fromisoformat(observed).isoformat()==observed)
        valid=[]
        failed=[]
        # A supervised observation has its own receipt. It never occupies a
        # scheduled retry slot or changes the outcome of another target.
        for index,folder in [(0,base),(1,base/'retry1'),(2,base/'retry2'),
                             (1,base/'advance1'),(2,base/'advance2'),
                             (None,base/'supervised'/day)]:
            at=None
            try:
                if index is None:
                    check(not folder.parent.is_symlink())
                check(not folder.is_symlink())
                if not folder.exists():
                    continue
                path=folder/'result.json'
                if not path.exists():
                    failed.append((None,'Capture unfinished'))
                    continue
                parent=read(path)
                end=instant(parent['finished'])
                if index is None:
                    check(parent.get('kind')=='supervised_advance' and 'retry' not in parent
                          and parent.get('targets')==[day] and parent.get('pages')==[]
                          and parent.get('status')=='saved_locally'
                          and isinstance(parent.get('available_dates'),list)
                          and instant(parent['started']).astimezone(CT).date().isoformat()==observed)
                else:
                    check(parent.get('retry',0)==index and parent.get('kind')!='supervised_advance')
                check(parent['day']==observed
                      and end.astimezone(CT).date().isoformat()==observed
                      and instant(parent['started'])<=end<=now)
                at=end
                if parent.get('window_error') and 'available_dates' not in parent:
                    failed.append((at,advance_reason(dict(error=parent['window_error'],
                                                         diagnostic=parent.get('diagnostic',{})))))
                    continue
                if parent.get('window_error') or 'available_dates' not in parent:
                    failed.append((at,'Date menu unavailable'))
                    continue
                menu=parent['available_dates']
                if index is None or folder.name.startswith('advance'):
                    targets=parent['targets']
                    check(set(targets)<=set(menu) and set(targets)==set(parent['future']) and all(t>observed for t in targets))
                    if day not in targets:continue
                    menu=targets
                check(menu and menu==sorted(set(menu))
                      and all(date.fromisoformat(x).isoformat()==x for x in menu)
                      and set(parent['future'])=={x for x in menu if x>observed})
                if day not in menu:
                    failed.append((at,'Date not listed'))
                    continue
                entry=parent['future'][day]
                reviewed=None
                if 'error' in entry:
                    if entry['error']=='probability_total':
                        candidate=read(Path(__file__).with_name('cooper_reviewed_pages.json')).get(day)
                        if candidate and hashlib.sha256(path.read_bytes()).hexdigest()==candidate['parent']:
                            reviewed=candidate
                    if reviewed is None:
                        failed.append((at,advance_reason(entry)))
                        continue
                received,games=verified_snapshot(folder,parent,day,now,reviewed=reviewed)
                digest=reviewed['pages'] if reviewed is not None else entry['sha256']
                valid.append((received,digest,games))
            except Exception:
                # No raw input, exception text or partial rows in the web response.
                failed.append((at,'Archive unverified'))
        chosen=max(valid,key=lambda row:row[0],default=None)
        if chosen and any(v[0]==chosen[0] and v[1]!=chosen[1] for v in valid):
            return None,[],('Conflicting captures',observed)
        if failed and warning is None:
            stamp,reason=max(failed,key=lambda x:(x[0] is None,x[0]))
            if not chosen or stamp is None or stamp>=chosen[0]:
                warning=(reason,advance_time(stamp) if stamp else observed)
        if chosen:
            return chosen[0],chosen[2],warning
    return None,[],warning or ('No capture yet','')


def schedule_candidates(teams, day, events, games, *, game_day=False):
    """Yield only unique ordered pairs, respecting provider-specific bindings."""
    from collections import Counter
    sides = ("away", "home")
    def names(e):
        return tuple(key(e[s]["location"]) for s in sides)

    # COOPER IDs are source-specific. Never use a broad text substitution.
    aliases=read(Path(__file__).with_name('cooper_names.json'))
    by_id={row['tid']:row for row in aliases}
    check(len(by_id)==len(aliases)==len({row['id'] for row in aliases}))
    titles={row['title'] for row in aliases}
    bound_ids=set(row["id"] for row in aliases)
    def resolved(t):
        _,tid,title=t
        a=by_id.get(tid)
        if a is None:
            return '' if title in titles else key(title)
        reg=teams.get(a['id'])
        if (title!=a['title'] and not (game_day and title==a['location'])):
            return ''
        if (not reg or a['program']!=reg['program_id']
                or a['location']!=reg['location']):
            return ''
        return key(a['location'])

    def alias_agreement(t,side,event):
        a=by_id.get(t[1])
        if not a:
            return not game_day or event[side]['id'] not in bound_ids
        # A shared campus name is insufficient for a future Columbia College.
        if a['title']=='Columbia College' and (event['id']!=a['event'] or day!=a['date']):
            return False
        return event[side]['id']==a['id'] and event[side]['program_id']==a['program']

    lookup=Counter(key(t['location']) for t in teams.values())
    by_pair=Counter(tuple(sorted(names(e))) for e in events)
    forecast_pairs=Counter(tuple(sorted(resolved(t) for t in g['teams'])) for g in games)
    provider_ids=Counter(t[1] for g in games for t in g['teams'])
    provider_names=Counter(resolved(t) for g in games for t in g['teams'])
    for index,g in enumerate(games):
        if game_day and (tuple(t[0] for t in g['teams'])!=sides or type(g['neutral']) is not bool
                         or any(not t[1] for t in g['teams'])):
            continue
        order=tuple(resolved(t) for t in g['teams'])
        k=tuple(sorted(order))
        if (forecast_pairs[k]!=1 or by_pair[k]!=1 or order[0]==order[1]
                or any(not name or lookup[name]!=1 or provider_names[name]!=1 for name in order)
                or any(provider_ids[t[1]]!=1 for t in g['teams'])):
            continue
        current=[e for e in events if names(e)==order and e['neutral'] is g['neutral']]
        if len(current)!=1:
            continue
        event=current[0]
        if not all(alias_agreement(t,side,event) for t,side in zip(g['teams'],sides,strict=True)):
            continue
        yield index,event


def advance_links(pilot,day,now,events,teams,games):
    """Only link unique ordered opponents still on the original schedule."""
    sides=('away','home')
    label='schedule-'+day
    def names(e):
        return tuple(key(e[s]['location']) for s in sides)
    def pair(e):
        return tuple(sorted(names(e)))
    def eligible(e):
        return (e['state']=='pre' and e['status']=='STATUS_SCHEDULED'
                and now<instant(e['tip']) and type(e['neutral']) is bool)
    def same_event(old,e):
        return (eligible(old) and eligible(e) and old['id']==e['id'] and old['neutral']==e['neutral']
                and instant(old['tip'])==instant(e['tip']) and names(old)==names(e)
                and all(old[s]['id']==e[s]['id'] and e[s]['id'] in teams
                        and old[s]['program_id']==e[s]['program_id']==teams[e[s]['id']]['program_id']
                        and e[s]['program_id'] and e[s]['name']==teams[e[s]['id']]['display_name']
                        and e[s]['location']==teams[e[s]['id']]['location'] for s in sides))

    prior_schedule=None
    first_receipt=instant(games[0]['received'])
    links={}
    for index,event in schedule_candidates(teams,day,events,games):
        g=games[index]
        k=pair(event)
        receipt=instant(g['received'])
        # Pages can arrive seconds apart. Use the schedule at the first
        # page of this observation, then require compatibility with today's.
        if prior_schedule is None:
            start,end,report=latest_run(pilot,first_receipt)
            old=[e for e in report['games'] if e['schedule']==label]
            check(first_receipt-start<=timedelta(minutes=75) and label not in report['blocked_schedules']
                  and report['days'][day]==len(old)==len({e['id'] for e in old})
                  and all(start<=instant(e['observed'])<=end for e in old)
                  and not any(i['source'] in (day,label,'schedule') or
                              i['source'].startswith(label+'[') for i in report['issues']))
            prior_schedule=old
        prior=[e for e in prior_schedule if pair(e)==k]
        if len(prior)!=1 or not same_event(prior[0],event):
            continue
        if 'issue' in g:
            links[event['id']]=dict(issue=g['issue'])
            continue
        links[event['id']]=dict(values=[g['cells'][j] for j in (2,5)],
                                 precision=g['precision'],received=advance_time(receipt))
    return links


def attach_advance(state,pilot,day,now,events,teams,blocked):
    try:
        when,games,notice=advance_observation(pilot.parent,day,now)
        if notice:
            reason,stamp=notice
            if games or reason not in ('Date not listed','No capture yet'):
                state['alerts'].append('COOPER · '+reason+' · '+stamp+
                                        ('. Earlier COOPER archive available.' if games else ''))
        if not games:
            state['capture']=notice[0]
            return
        if blocked:
            state['capture']='Schedule unverified'
            return
        links=advance_links(pilot,day,now,events,teams,games)
        lead=(date.fromisoformat(day)-when.astimezone(CT).date()).days
        held=sum('issue' in g for g in games)
        status='Partial' if held else ('Verified' if len(links)==len(events) else 'Match unverified')
        state.update(capture=status,lead=lead,advanceTime=advance_time(when))
        if held:
            noun='forecast' if len(games)==1 else 'forecasts'
            state['alerts'].append(f'COOPER · {held} of {len(games)} {noun} withheld by the probability check.')
        if len(links)!=len(events) or len(links)!=len(games):
            state['alerts'].append(f"COOPER · {len(links)} verified matches for {len(events)} ESPN games and {len(games)} forecasts.")
        for row in state['rows']:
            linked=links.get(row['id'])
            if linked is None:
                row['forecastNote']='Match unverified'
            elif 'issue' in linked:
                reason=linked['issue']
                row['forecastNote']={'probability_total':'Percentages do not total 100%',
                    'bound_total':'Bounds do not agree','incompatible_bounds':'Bounds do not agree',
                    'bad_percent':'Invalid percentage','probability_range':'Percentage out of range'
                }.get(reason,'Probability check failed')
            else:
                row['advance']=linked
    except Exception:
        state['capture']='Verification failed'
        state['alerts'].append('COOPER · The archive or its ESPN schedule could not be verified.')


def preview(pilot, day, now):
    state=dict(day=day,preview=True,rows=[],alerts=[],quote="Unavailable",pages=0,capture="No capture yet")
    label="schedule-"+day
    try:
        start,end,r=latest_run(pilot,now)
        state["quote"]=end.astimezone(CT).strftime("%b %d · %I:%M %p")
        events=[e for e in r["games"] if e["schedule"]==label]
        check(type(r["days"][day]) is int and r["days"][day]==len(events)==len({e["id"] for e in events}))
        check(not any(i["source"] in (day,label,"schedule") or i["source"].startswith(label+"[") for i in r["issues"]))
        stale=now-start>timedelta(minutes=75)
        blocked=label in r["blocked_schedules"]
        catalog_error=any(i["source"].startswith(("catalog","markets-")) for i in r["issues"])
        if stale:state["alerts"].append("The saved ESPN schedule is over 75 minutes old. Kalshi prices are hidden.")
        if not events:
            state.update(headline="No games scheduled",note="ESPN listed no games in the saved schedule for this date.")
            return state
        if blocked:state["alerts"].append("ESPN schedule validation blocked Kalshi matching for this date.")
        if catalog_error:state["alerts"].append("Kalshi market list unavailable. Showing the ESPN schedule.")
        teams=current_teams(pilot)
        state["alerts"].extend(selected_review(events,teams))
        rows=[]
        failures={i["source"]:i.get("reason","") for i in r["issues"]}
        for e in events:
            tip=instant(e["tip"])
            check(start<=instant(e["observed"])<=end and tip.astimezone(ZoneInfo("America/New_York")).date().isoformat()==day)
            pair=[e["away"],e["home"]]
            check(pair[0]["id"]!=pair[1]["id"])
            codes,leagues=[],[]
            nd=False
            known=True
            for t in pair:
                entry=teams.get(t["id"])
                if not entry or (entry["location"],entry["display_name"])!=(t["location"],t["name"]):
                    codes.append("—")
                    known=False
                    continue
                codes.append(entry["espn_code"] or "—")
                conf=entry["conference"].removesuffix(" Conference")
                if conf and conf not in leagues:leagues.append(conf)
                nd |= entry["division"]=="outside_D1"
            when=tip.astimezone(CT)
            row=dict(a=pair[0]["location"],b=pair[1]["location"],id=e["id"],leagues=leagues,neutral=e["neutral"],
                     nd=nd,t=codes+["24466b","526780"],tip=when.strftime("%H:%M:%S"),order=tip.timestamp(),
                     tipDay=when.strftime("%a") if when.date().isoformat()!=day else "",status="pre")
            ticker=e.get("candidate_home_yes")
            reason={"deferred":"No two-sided price at last check · retry within 6 hours","inactive":"Inactive market","ambiguous":"Ambiguous market","unmatched":"No matched market",
                    "not_scheduled":"Schedule pending","source_incomplete":"Matching unavailable"}.get(e["book"],"No verified price")
            if stale or blocked or catalog_error: reason="Unavailable"
            elif not known:reason="Team review"
            elif e.get("match_reason")=="unregistered_team":reason="Awaiting next scan"
            elif e["book"]=="failed":
                reason="No two-sided price" if failures.get(ticker,"").endswith("missing resting bids") else "Order book unverified"
            elif e["book"]=="observed":
                try:
                    at=instant(e["received"])
                    bid,ask=float(e["bid"]),float(e["ask"])
                    check(e["match"] in ("exact","alias") and e["state"]=="pre" and e["status"]=="STATUS_SCHEDULED")
                    check(start<=at<=end<=now<tip and 0<bid<ask<1 and r["markets"][ticker]["status"]=="active")
                    check(all(teams[t["id"]]["program_id"]==t["program_id"] for t in pair))
                    check(sum(other.get("candidate_home_yes")==ticker for other in r["games"])==1)
                    row.update(ticker=ticker,bid=round(100*bid,4),ask=round(100*ask,4),received=clock(at))
                    reason=""
                except BAD:
                    reason="Price unverified"
            row["marketNote"]=reason
            rows.append(row)
        state["rows"]=rows
        attach_advance(state,pilot,day,now,events,teams,blocked)
    except BAD:
        state.update(headline="Schedule unavailable",note="Pops’ Edge could not verify the saved ESPN schedule or local registry for this date.")
    return state


class SnapshotError(Exception):
    """Only display fixed descriptions, never exception text from stored data."""


@contextmanager
def verifying(description):
    try:
        yield
    except BAD as exc:
        raise SnapshotError(description) from exc


def capture_problem(attempt):
    reason = attempt.get("reason")
    if reason in ("delivery_interruption","inbox_unavailable"):
        return "COOPER archive delivery failed."
    detail = {"TargetClosedError":"The browser session closed.",
              "network_interruption":"The network connection was interrupted.",
              "check_login_or_game_frame":"The sign-in or game table could not be verified."}
    return "COOPER · Capture failed. "+detail.get(reason,"Check the health report on the Mini.")


def collection_messages(report, day, events):
    """Summarize saved errors without exposing raw exceptions or blaming the wrong date."""
    from collections import Counter
    selected = {e.get("candidate_home_yes") for e in events}
    label = "schedule-"+day
    counts = Counter()
    for issue in report["issues"]:
        source = issue["source"]
        reason = issue.get("reason","")
        if source in ("schedule",day,label) or source.startswith(label+"["):
            message = "ESPN schedule lookup or validation failed"
        elif source.startswith("schedule-") or re.fullmatch(r"\d{4}-\d{2}-\d{2}",source):
            message = "ESPN schedule issue on another date"
        elif source == "catalog" or source.startswith("markets-"):
            message = "Kalshi market list could not be loaded or matched"
        elif source.startswith("KXNCAAMBGAME-"):
            if reason.endswith("missing resting bids"):
                message = "Kalshi had no two-sided price"
            elif "HTTP " in reason or "timeout" in reason.lower() or "timed out" in reason.lower():
                message = "Kalshi order book lookup failed"
            else:
                message = "Kalshi order book could not be verified"
            if source not in selected:
                message += " for another date" if any(e.get("candidate_home_yes")==source for e in report["games"]) else " (date unverified)"
        elif source=="team-review":
            message = "Pops’ Edge could not save the team review list"
        else:
            message = "Pops’ Edge recorded an issue with an unidentified source"
        counts[message]+=1
    if label in report.get("blocked_schedules",[]) and not any(m.startswith("ESPN schedule lookup") for m in counts):
        counts["ESPN schedule validation blocked market matching for this date"]+=1
    return [m+("." if n==1 else f" ({n} cases).") for m,n in counts.items()]


def game_day_matches(folder, day, registry, events, source_games):
    """Bind ordinary imports to the saved men's schedule at observation time."""
    from collections import Counter
    from urllib.parse import parse_qs, urlsplit

    receipt = read(folder / ("schedule-"+day+".json"))
    url = urlsplit(receipt["url"])
    check(receipt["status"]==200 and url.scheme=="https" and url.netloc=="site.api.espn.com"
          and url.path=="/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard"
          and parse_qs(url.query).get("dates")==[day.replace("-", "")])

    def opponents(e):
        return frozenset((e["away"]["id"], e["home"]["id"]))
    pairs = Counter(opponents(e) for e in events)
    matches = {}
    for i, event in schedule_candidates(registry, day, events, source_games, game_day=True):
        if (not event["id"] or pairs[opponents(event)]!=1
                or instant(event["observed"])!=instant(receipt["received"])):
            continue
        for side in ("away", "home"):
            actual = event[side]
            reg = registry.get(actual["id"])
            if (not reg or not re.fullmatch(r"MBB-[0-9]{4}", reg["program_id"])
                    or actual["location"]!=reg["location"]
                    or actual["name"]!=reg["display_name"] or actual["program_id"]!=reg["program_id"]):
                break
        else:
            matches[i] = event
    return matches


def market(pilot, day, received, rows, alerts, source_games):
    # Use one hourly snapshot for the entire slate. Never shop for an older successful quote.
    runs = []
    for folder in (pilot/"archive").glob("*-*"):
        if not re.fullmatch(r"\d{8}T\d{6}Z-[0-9a-f]{32}", folder.name):
            continue
        at = datetime.strptime(folder.name[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        if received-timedelta(minutes=75) <= at <= received:
            runs.append((at,folder))
    last = max(t for t,_ in runs)
    folder, = [f for t,f in runs if t==last]
    check(not folder.is_symlink())
    report = read(folder/"report.json")
    end = instant(report["finished"])
    check(report["version"]=="ncaa-pilot-3" and report["authority"]=="none" and last<=end<=received)
    with verifying("The saved ESPN schedule could not be verified."):
        events = [e for e in report["games"] if e["schedule"]=="schedule-"+day]
    alerts.extend(collection_messages(report, day, events))
    try:
        alerts.extend(selected_review(events,current_teams(pilot)))
    except BAD:
        alerts.append("Pops’ Edge could not check the team registry for this date.")
    if report["days"].get(day)!=len(events) or len(events)!=len({e["id"] for e in events}):
        alerts.append("ESPN schedule for this date is missing or inconsistent. Showing COOPER forecasts only.")
        return "Unavailable", None
    try:
        registry = registry_for(pilot, report["registry_sha256"], unique=bool(source_games))
    except BAD:
        alerts.append("Pops’ Edge could not verify its team registry. Showing COOPER forecasts only.")
        return "Unavailable", None
    if source_games:
        with verifying("The saved ESPN schedule or team identities could not be verified."):
            label = "schedule-"+day
            check(label not in report.get("blocked_schedules", []) and not any(
                issue["source"] in (day, label, "schedule") or issue["source"].startswith(label+"[")
                for issue in report["issues"]))
            matches = game_day_matches(folder, day, registry, events, source_games)
    for index, row in enumerate(rows):
        with verifying("The saved ESPN matchup or tipoff could not be verified."):
            if source_games:
                if index not in matches:
                    continue
                e = matches[index]
            else:
                # Date proofs already supplied the validated locations.
                candidates = [e for e in events if [key(e[s]["location"]) for s in ("away","home")]
                              == [key(row["a"]),key(row["b"])]]
                if len(candidates)!=1:
                    continue
                e = candidates[0]
            tip = instant(e["tip"])
            check(last<=instant(e["observed"])<=end and tip.astimezone(ZoneInfo("America/New_York")).date().isoformat()==day)
            for i,side in enumerate(("away","home")):
                team = e[side]
                reg = registry.get(team["id"])
                if reg and reg["program_id"]==team.get("program_id"):
                    row["t"][i] = reg["espn_code"] or "N/D1"
                    conf = reg["conference"].removesuffix(" Conference")
                    if conf and conf not in row["leagues"]:
                        row["leagues"].append(conf)
            status = "earlier" if e["state"] in ("in","post") or tip<=received else "unknown"
            if e["state"]=="pre" and e["status"]=="STATUS_SCHEDULED" and received<tip:
                status = "pre"
            row.update(id=e["id"],status=status,tip=tip.astimezone(CT).strftime("%H:%M:%S"))
        with verifying("The saved Kalshi market or price could not be verified."):
            if row.get("bounded") or row.get("withheld") or status!="pre" or e["book"]!="observed" or e.get("match") not in ("exact","alias"):
                continue
            ticker = e["candidate_home_yes"]
            at = instant(e["received"])
            bid,ask = float(e["bid"]),float(e["ask"])
            check(last<=at<=end and 0<bid<ask<1 and report["markets"][ticker]["status"]=="active"
                  and sum(x.get("candidate_home_yes")==ticker for x in events)==1)
            row.update(ticker=ticker,received=clock(at),bid=round(100*bid,4),ask=round(100*ask,4))
    return clock(end), len(events)


def snapshot(root, day, now):
    state = dict(day=day, rows=[], alerts=[], capture="Unavailable", quote="Unavailable", pages=0)
    attempt = None
    failed = False
    retried = False
    source = root/"COOPER"
    try:
        directory = source/"attempts"/day
        results = [directory/"result.json",directory/"retry1/result.json",directory/"retry2/result.json"]
        attempts = [read(path) for path in results if path.exists()]
        attempt = attempts[-1] if attempts else read(source/"status.json")
        if attempt["day"]==day:
            state["capture"] = " → ".join(a["status"] for a in attempts or [attempt])
            failed = attempt["status"]=="needs_review"
            retried = attempt["status"]=="saved_locally" and any(
                a["day"]==day and a["status"]=="needs_review" for a in attempts[:-1])
            if failed:
                state["alerts"].append(capture_problem(attempt))
                state["captureFailure"] = True
            elif attempt["status"]!="saved_locally":
                state["alerts"].append("COOPER capture needs review.")
    except BAD:
        state["alerts"].append("COOPER capture status unavailable.")
    try:
        store = source/"imports"
        sessions = read(store/"status.json")["sessions"]
        names = [s for s in sessions if s.startswith(day)]
        if not names:
            if failed:
                from ncaa_day import classify
                outcome=classify(root,attempt,now)
                if outcome:
                    label,note=outcome
                    state.pop("captureFailure")
                    state.update(capture=label.title(), headline=("No games scheduled" if label=="NO GAMES" else "Predictions pending"),note=note,alerts=[])
                elif attempt.get("reason")=="day_unavailable":
                    state["alerts"]=["COOPER date unavailable. The saved ESPN schedule could not be verified."]
            else:
                state["alerts"].append("No COOPER import recorded for this date.")
            return state
        name, = names
        source_games = []
        received, rows, pages = imported(store/name,day,sessions[name],now,source_games=source_games)
        check(rows and pages)
        state.update(rows=rows,pages=pages,received=clock(received))
        excluded = sum(bool(row.get("withheld")) for row in rows)
        if excluded:
            state["alerts"].append(f"COOPER probability checks withheld {excluded} of {len(rows)} forecasts.")
        # Resolve only the capture warning, after the entire import passes validation.
        # Keep the original attempt chain and actual receipt time for the Imports tab.
        if failed or retried:
            if failed:
                state.pop("captureFailure")
                state["alerts"].pop(0)
            state["recovery"] = "retry" if retried and attempt.get("session")==name else "separate import"
            state["failureHistory"] = capture_problem(attempt if failed else attempts[0])
            if day==now.astimezone(CT).date().isoformat():
                midnight = datetime.combine(date.fromisoformat(day)+timedelta(days=1),datetime.min.time(),CT)
                state["recoveryUntil"] = int(midnight.timestamp()*1000)
    except BAD:
        state["alerts"].append("COOPER import incomplete, ambiguous or unavailable. Check the Mini’s import records.")
        return state
    try:
        import copy
        linked = copy.deepcopy(rows)
        stamp, count = market(root/"NCAA-pilot-202612",day,received,linked,state["alerts"],source_games)
        if count is None:
            return state
        state.update(rows=linked,quote=stamp,events=count)
        unmatched = len([r for r in linked if not r["id"]])
        if unmatched or count!=len(rows):
            state["alerts"].append(f"{count} ESPN games · {len(rows)} COOPER forecasts · {unmatched} forecasts without a unique ESPN match.")
    except SnapshotError as exc:
        state["alerts"].append(str(exc)+" Showing COOPER forecasts only.")
    except BAD:
        state["alerts"].append("Pops’ Edge could not verify the saved ESPN and Kalshi data from the 75 minutes before import. Showing COOPER forecasts only.")
    return state


def render(query, performance=False, *, root, now=None):
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(CT).date().isoformat()
    day, = query.get("date",[today])
    check(not set(query)-{"date"} and date.fromisoformat(day).isoformat()==day)
    last=(now.astimezone(CT).date()+timedelta(days=6)).isoformat()
    check(day <= (today if performance else last))
    pilot=root/"NCAA-pilot-202612"
    data = preview(pilot,day,now) if day>today else snapshot(root,day,now)
    data["lastDay"]=last
    if day==today and not data["rows"] and data.get("headline")!="No games scheduled":
        try:
            _,_,r=latest_run(pilot,now)
            events=[e for e in r["games"] if e["schedule"]=="schedule-"+day]
            data["alerts"].extend(selected_review(events,current_teams(pilot)))
        except BAD:
            pass  # A failed daily capture already has its own diagnostic.
    if performance:
        from ncaa_scores import history
        try:data['performance']=history(root,day,now)
        except BAD:data['performance']=dict(games=[],notes=['Pops’ Edge could not verify the saved performance records.'])
    data.update(today=today,tab=int(performance),version=Path(__file__).with_name("VERSION").read_text().strip())
    def safe(v):
        if isinstance(v,str):
            return html.escape(v,quote=False)
        if isinstance(v,list):
            return [safe(x) for x in v]
        if isinstance(v,dict):
            return {k:safe(x) for k,x in v.items()}
        return v
    payload = json.dumps(safe(data),allow_nan=False)
    return Path(__file__).with_name("ncaa.html").read_text().replace("__SLATE__",payload).encode()
