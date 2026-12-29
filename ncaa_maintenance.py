"""Local ESPN identity review. Never modify a provider observation or infer a Kalshi alias."""
import csv, hashlib, io, json, re
import ncaa_aliases as a
import ncaa_collect as n
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

CSV="ncaa_teams_2026_27.csv"
CT=ZoneInfo("America/Chicago")
def sha(raw):return hashlib.sha256(raw).hexdigest()
def require(ok,reason):
    if not ok:raise ValueError(reason)
def read(path):
    require(not path.is_symlink() and path.stat().st_size<32000000,"Invalid input")
    return path.read_bytes()
def queue(root):
    rows=list(csv.DictReader(io.StringIO(read(root/"collector"/CSV).decode())))
    by_id={r["espn_id"]:r for r in rows}
    require(len(rows)==len(by_id) and len(rows)>=470,"Registry unavailable")
    folder=root/"archive/team-review"
    require(folder.is_dir() and not folder.is_symlink(),"Review archive unavailable")
    pending={}
    for path in sorted(folder.glob("*.json")):
        raw=read(path)
        require(path.stem==sha(raw),"Review record changed")
        item=json.loads(raw)
        key=item["id"]
        old=by_id.get(key)
        if old and (old["location"],old["display_name"])==(item["location"],item["name"]):
            continue
        if old or key in pending or item["division"]!="unknown":
            item["division"]="conflict"
        pending[key]=item
    return rows,pending

def check_run(root,now):
    archive=root/"archive"
    p=max(archive.glob("20*Z-*/report.json"))
    require(not p.parent.is_symlink(),"Invalid archive folder")
    report=json.loads(read(p))
    end=datetime.fromisoformat(report["finished"])
    require(report["version"]=="ncaa-pilot-3" and report["authority"]=="none"
            and timedelta(0)<=now-end<=timedelta(minutes=75),"No recent completed collection")
    return p.parent,report

def inspect(root,now):
    rows,pending=queue(root)
    folder,r=check_run(root,now)
    for item in pending.values():item["games"]=[]
    for e in r["games"]:
        for side,opposite in (("away","home"),("home","away")):
            team=e[side]
            if team["id"] not in pending:continue
            item=pending[team["id"]]
            item["games"].append(dict(date=e["schedule"][9:],opponent=e[opposite]["location"],event=e["id"]))
    return dict(checked=now.isoformat(),run=folder.name,registered=len(rows),pending=list(pending.values()),
                current=sha(read(root/"collector"/CSV)),observed=r["registry_sha256"])

def propose(root,verified,now):
    """Require independent school evidence plus a current ESPN receipt and full replay."""
    arc=root/"archive"
    reg=root/"collector"/CSV
    original=read(reg)
    require(sha(original)==verified["base"],"Registry changed")
    rows,pending=queue(root)
    folder,r=check_run(root,now)
    known={value.strip().casefold() for row in rows for value in
           (row["location"],row["display_name"],row["kalshi_label"],row["espn_code"]) if value}
    seq=max(int(row["program_id"][4:]) for row in rows)
    out=io.StringIO()
    writer=csv.writer(out,lineterminator="\n")
    added=[]
    for entry in verified["teams"]:
        key=entry["id"]
        item=pending[key]
        require(item["division"]=="unknown" and entry["division"]=="outside_D1","Review required")
        url=urlsplit(entry["school_url"])
        require(url.scheme=="https" and url.hostname and entry["school_note"].strip(),"School confirmation required")
        events=[e for e in r["games"] if any(e[s]["id"]==key for s in ("away","home"))]
        require(events,"Not in current ESPN window")
        for e in events:
            day=e["schedule"]
            require(re.fullmatch(r"schedule-\d{4}-\d{2}-\d{2}",day) and day not in r["blocked_schedules"],"ESPN check failed")
            meta=json.loads(read(folder/(day+".json")))
            raw=read(folder/(day+".raw"))
            require(meta["status"]==200 and sha(raw)==meta["sha256"],"ESPN receipt mismatch")
            game,=[g for g in json.loads(raw)["events"] if g["id"]==e["id"]]
            t,=[s["team"] for s in game["competitions"][0]["competitors"] if s["team"]["id"]==key]
            require((t["location"],t["displayName"],t["abbreviation"])==(item["location"],item["name"],entry["code"])
                    and not t.get("conferenceId"),"ESPN identity or conference conflict")
        fields=[item["location"],item["name"],entry["code"]]
        require(all(x.strip() and x==x.strip() and x.casefold() not in known and x[0] not in "=+-@" and x.isprintable()
                    for x in fields) and re.fullmatch("[A-Z0-9&]{2,8}",fields[2]),"Ambiguous name or code")
        known.update(x.casefold() for x in fields)
        seq+=1
        writer.writerow([f"MBB-{seq:04}","outside_D1","",key,*fields,"","",""])
        added.append(key)
    require(added and original.endswith(b"\n"),"No additions or malformed registry")
    candidate=original+out.getvalue().encode()
    registry=a.Registry(candidate)
    require(len(registry.teams)==len(rows)+len(added),"Count mismatch")
    for path in sorted(arc.glob("20*Z-*/report.json")):
        report=json.loads(read(path))
        games=report["games"]
        eligible=[g for g in games if g["schedule"] not in report.get("blocked_schedules",[])]
        prior={g["id"]:g["candidate_home_yes"] for g in eligible if g.get("candidate_home_yes")}
        n.candidates(eligible,report["markets"],registry)
        after={g["id"]:g["candidate_home_yes"] for g in eligible if g.get("candidate_home_yes")}
        require(prior.items()<=after.items() and len(after)==len(set(after.values())),"Market replay conflict")
        require(not any(g[s]["id"] in added and g[s]["division"]=="conflict" for g in eligible for s in ("away","home")),"Prior ESPN conflict")
    require(read(reg)==original,"Concurrent change")
    return candidate
