"""Read-only summaries for Operations. No collector imports or provider requests."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from html import escape
import json
import sqlite3
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
DAY = 86400
SPORTS = ("NFL", "NCAA")
BAD = (ValueError, TypeError, AttributeError, KeyError, OSError, OverflowError, sqlite3.Error)


def fmt(t):
    return datetime.fromtimestamp(t, CT).strftime("%b %d, %I:%M %p").replace(" 0", " ")


def stamp(s):
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("Timestamp missing time zone")
    return t.timestamp()


def read(p):
    return json.loads(p.read_bytes())


def traffic(path, now):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=.3)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        first = db.execute("SELECT min(queued) FROM calls WHERE sport IN ('NFL','NCAA')").fetchone()[0]
        if first is None or first > now:
            raise ValueError("No valid history")
        rows = db.execute("""SELECT sport,kind,queued,sent,status,outcome,retry FROM calls
          WHERE queued BETWEEN ? AND ? AND sport IN ('NFL','NCAA') ORDER BY queued""",
          (now-7*DAY, now)).fetchall()
    return first, rows


def schedule(data, support, start, now):
    # Count collection opportunities once per scheduled game/side, never per retry.
    prefix = datetime.fromtimestamp(start, timezone.utc).strftime("%Y%m%dT%H%M%S")
    events = []
    for sport, root, name in (
        ("NFL",data/"periodic-v1/runs","receipt.json"),
        ("NCAA",support/"NCAA-pilot-202612/archive","report.json")):
        if not root.is_dir():
            raise OSError("Missing collector directory")
        for d in root.glob("20*"):
            if d.name[:15] < prefix:
                continue
            path = d/name
            if not path.exists():
                events.append((sport,stamp_from_name(d),Counter(incomplete=1)))
                continue
            r = read(path)
            t = stamp(r["start"] if sport=="NFL" else read(d/"start.json")["started"])
            if not start <= t <= now:
                continue
            c = Counter(runs=1)
            if sport == "NFL":
                for g in r["prices"].values():
                    for team in (g["game"]["home"],g["game"]["away"]):
                        c["usable" if team in g["quotes"] else "other"] += 1
                if any(key.startswith("Kalshi") for key,_ in r["issues"]):
                    c["flagged"] += 1
            else:
                empty = {i["source"] for i in r["issues"]
                         if i["reason"]=="ValueError: missing resting bids"}
                for g in r["games"]:
                    state = g["book"]
                    if state=="failed":
                        c["thin" if g.get("candidate_home_yes") in empty else "other"] += 1
                    elif state=="observed":
                        c["usable"] += 1
                    elif state=="deferred":
                        c["deferred"] += 1
                    elif state not in ("not_scheduled","start_passed"):
                        c["unmatched"] += 1
                if any(i["source"] not in empty for i in r["issues"]):
                    c["flagged"] += 1
            events.append((sport,t,c))
    if not (data/"kalshi").is_dir():
        raise OSError("Missing NFL discovery archive")
    for p in (data/"kalshi").glob("run-*/shared-discovery.json"):
        if p.stat().st_mtime < start:
            continue
        marker=read(p)
        t=stamp(marker["opened_at"])
        if not start<=t<=now:
            continue
        complete=p.with_name("complete.json")
        if not complete.is_file():
            events.append(("NFL",t,Counter(incomplete=1)))
            continue
        summary=read(p.with_name("summary.json"))
        count=marker["reused"]
        if (type(count) is not int or count<2 or summary["shared_requests"]!=count
                or summary["discovery_source"]!=marker["source"]):
            raise ValueError("Conflicting discovery receipts")
        events.append(("NFL",t,Counter(reused=count)))
    return events


def stamp_from_name(d):
    return datetime.strptime(d.name[:15],"%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc).timestamp()


def rollup(start,now,rows,events):
    totals={sport:Counter() for sport in SPORTS}
    for r in rows:
        if not start <= r["queued"] <= now:
            continue
        c=totals[r["sport"]]
        state=r["outcome"]
        if state in ("deadline","duplicate","cooldown","storage"):
            c["holds"]+=1
            c[state]+=1
            continue
        if r["sent"] is None:
            c["pending"]+=1
            continue
        c["sent"]+=1
        c["books"]+=int(r["kind"]=="book")
        c["retry"]+=int(r["retry"]>0)
        if state=="ok" and r["status"]==200:
            c["ok"]+=1
        elif r["status"]==429:
            c["limited"]+=1
        elif state=="started":
            c["pending"]+=1
        else:
            c["errors"]+=1
        c["last"]=max(c["last"],r["sent"])
    for sport,t,counts in events:
        if start<=t<=now:
            totals[sport].update(counts)
    return totals


def section(totals,start,partial):
    all_counts=sum(totals.values(),Counter())
    saved=all_counts["deferred"]+all_counts["reused"]+all_counts["duplicate"]
    def card(value,title):
        return f'<div><strong>{value:,}</strong><span>{title}</span></div>'
    def row(sport):
        c=totals[sport]
        available=c["usable"]+c["thin"]+c["other"]
        ratio=f'{c["usable"]:,} / {available:,} ({c["usable"]/available:.0%})' if available else "—"
        last=fmt(c["last"]) if c["last"] else "—"
        avoided=c["deferred"]+c["reused"]+c["duplicate"]
        values=(sport,c["sent"],c["ok"],c["books"],ratio,avoided,c["limited"],c["errors"],last)
        return "<tr>"+"".join("<td>"+escape(str(v))+"</td>" for v in values)+"</tr>"
    caption=("Partial history since " if partial else "From ")+fmt(start)+" CT"
    nc=totals["NCAA"]
    nfl=totals["NFL"]
    warning=""
    if all_counts["incomplete"] or all_counts["pending"] or all_counts["flagged"]:
        warning=(f'<p class="warn">{all_counts["incomplete"]} incomplete runs · {all_counts["pending"]} unsettled requests · '
                 f'{all_counts["flagged"]} runs with other issues. See source history below.</p>')
    return (f'<p>{caption} · Includes public checks and retries.</p><div class="kmetrics">'+
            card(all_counts["sent"],"Requests sent")+card(all_counts["usable"],"Scheduled quotes")+
            card(saved,"Calls avoided")+card(all_counts["limited"],"Rate limits (429)")+
            '</div><div class="kscroll"><table><thead><tr><th>Sport</th><th>Sent</th><th>HTTP 200</th>'
            '<th>Books</th><th>Usable / due</th><th>Avoided</th><th>429</th><th>Other errors</th>'
            '<th>Last request CT</th></tr></thead><tbody>'+''.join(row(s) for s in SPORTS)+'</tbody></table></div>'+
            f'<p><b>NCAA</b> · {nc["thin"]} one-sided or empty books · {nc["other"]} other quote gaps · '
            f'{nc["unmatched"]} unmatched, inactive or unverified game checks.</p>'
            f'<p><b>NFL</b> · {nfl["other"]} scheduled team quotes unavailable · {nfl["reused"]} discovery requests reused.</p>'
            f'<p><b>Calls avoided</b> · {nc["deferred"]} NCAA deferrals + {nfl["reused"]} NFL reuses + '
            f'{all_counts["duplicate"]} suppressed duplicates. {all_counts["holds"]-all_counts["duplicate"]} other local holds excluded.</p>'+
            warning)


CSS="""<style>
#kalshi{padding:18px;margin:16px 0}#kalshi h2{font-size:20px;margin:0}
#kalshi p{font-size:14px;margin:7px 0}#kalshi b{color:#193953}
#kalshi .kmetrics{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:12px 0}
#kalshi .kmetrics div{background:#eef5f6;border-radius:8px;padding:12px}
#kalshi .kmetrics strong{display:block;color:#113b4c;font:700 25px/1.2 system-ui}
#kalshi .kmetrics span{color:#405969;font-size:13px}
#kalshi details{border-top:1px solid #dde7ed;padding-top:10px;margin-top:12px}
#kalshi .kscroll{overflow:auto}#kalshi table{font-variant-numeric:tabular-nums}
#kalshi td,#kalshi th{padding:9px;text-align:right;white-space:nowrap}
#kalshi td:first-child,#kalshi th:first-child{text-align:left}
@media(max-width:680px){#kalshi .kmetrics{grid-template-columns:1fr 1fr}#kalshi{padding:12px}}
</style>"""


def incidents(rows):
    failures=[r for r in rows if r["outcome"] not in ("ok","started","waiting")]
    if not failures:
        return ""
    entries=[]
    for r in reversed(failures[-10:]):
        label="HTTP "+str(r["status"]) if r["status"] and r["status"]!=200 else r["outcome"].replace("_"," ")
        entries.append("<li>"+escape(f'{fmt(r["queued"])} CT · {r["sport"]} · {r["kind"]} · {label}')+"</li>")
    return ('<details><summary>Recent errors and local holds · up to 7 days</summary>'
            '<ul>'+"".join(entries)+'</ul></details>')


def build(data,support,now):
    try:
        first,rows=traffic(support/"Kalshi/requests.sqlite",now)
        events=schedule(data,support,max(first,now-7*DAY),now)
        def window(span):
            start=max(first,now-span)
            return section(rollup(start,now,rows,events),start,first>now-span)
        week=window(7*DAY) if first<now-DAY else '<p>The same readings cover both windows until 24 hours are available.</p>'
        return (CSS+'<article id="kalshi"><h2>Kalshi activity · Last 24 hours</h2>'+window(DAY)+
                '<details><summary>Last 7 days</summary>'+week+'</details>'+incidents(rows)+
                '<details><summary>How coverage is counted</summary>'
                '<p>Each scheduled check counts once per NFL team or NCAA home contract. Retries, deferred games and unmatched games do not add to due quotes. '
                'A missing bid can prevent a usable quote even when the request succeeds. Team and game checks can repeat across runs.</p>'
                '<p>Request totals include all shared-client reads. Other errors include network failures and invalid response sizes. '
                'Quote counts come from completed scheduled receipts. A skipped request has no known price.</p></details>'
                '<p>MLB runs separately. Its schedule and Kalshi requests are combined in the source table below and excluded here.</p></article>')
    except BAD:
        return '<article id="kalshi" class="warn">Kalshi activity unavailable. Check the local request log and collector receipts.</article>'
