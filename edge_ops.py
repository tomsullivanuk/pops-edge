"""Mini-only operations view. Operational receipts never select research evidence."""
from pathlib import Path
import edge_health
import kalshi_panel
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from html import escape
from collections import defaultdict, Counter
import hashlib, json, os, time, re

CT = ZoneInfo("America/Chicago")
DAY = 86400

def read(path):
    return json.loads(path.read_bytes())

def stamp(s):
    return datetime.fromisoformat(s.replace("Z","+00:00")).timestamp()

def fmt(t):
    return datetime.fromtimestamp(t, CT).strftime("%b %d · %I:%M:%S %p") if t else "Unknown"

def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)

def seed(w, state):
    state.mkdir(mode=0o700, parents=True, exist_ok=False)
    _, files, folder = w.scan_inputs()
    if not folder["available"]: raise ValueError(folder["message"])
    books = [f for f in files if f["input_kind"]=="forecast"]
    if not books: raise ValueError("No workbook baseline")
    save(state/"baseline.json",dict(known=[f["fingerprint"] for f in books],
        baseline=max(f["modified_ns"] for f in books), at=time.time()))

def refresh_key(data, started):
    """Resolve a retained workbook attempt without following its original path."""
    from performance_reader import safe_path
    import nfl_excel_import as excel

    item = read(started)
    if 'forecast_sha256' in item:
        key = item['forecast_sha256']
        if 'verified' in item or not re.fullmatch('[0-9a-f]{64}', key):
            raise ValueError('Ambiguous refresh identity')
        return key

    # Older confirmed workbooks named a verification, not the source digest.
    # Resolve only its basename beneath this reader's own evidence tree.
    name = Path(item['verified']).name
    if not re.fullmatch('[0-9a-f]{64}[.]json', name):
        raise ValueError('Invalid verification identity')
    record = read(safe_path(data, 'forecasts/verified/' + name))
    key = record['source']['source_sha256']
    if record['verification_id'] != Path(name).stem or not re.fullmatch('[0-9a-f]{64}', key):
        raise ValueError('Unverified workbook attempt')
    folder = 'forecasts/sources/' + key
    raw = safe_path(data, folder + '/source.xlsx').read_bytes()
    excel.validate(record, raw, read(safe_path(data, folder + '/receipt.json')))
    return key


class Watch:
    def __init__(self,w,state):
        self.w,self.state=w,state
        self.pending=None
        self.latest=(0,"Starting","")
        self.history=[]
        if (state/"events.log").exists():
            self.history=[tuple(json.loads(line)) for line in reversed((state/"events.log").read_text().splitlines()[-30:]) if line.endswith("]")]

    def tick(self, *, prepare, generate):
        w=self.w
        base=read(self.state/"baseline.json")
        if w.lock.locked() or w._writer_handle is not None:
            return "Busy","NFL refresh or update in progress"
        paths, files, folder=w.scan_inputs()
        if not folder["available"]: return "Attention",folder["message"]
        from nfl_inbox import newest
        selected=newest(files)
        f=selected["forecast"]
        opt_in = self.state/'elway-auto.json'
        enabled = opt_in.exists() or opt_in.is_symlink()

        def idle(message):
            if enabled:
                from elway_admission import tick
                return tick(self, generate)
            return "Watching", f["name"] + message

        if enabled and f["state"] != "ready":
            if f["state"]=="not_downloaded":
                prepare(w.inbox,{"forecast":f})
            return idle("")
        if f["state"]!="ready":
            if f["state"]=="not_downloaded": prepare(w.inbox,{"forecast":f})
            self.pending=None
            return "Attention",f["message"]
        name,key=f["name"],f["fingerprint"]
        if key in base["known"]: return idle(" · present at activation")
        claim=self.state/(key+".json")
        if claim.exists():
            matched=[p for p in (w.data/"refreshes").glob("*/started.json") if refresh_key(w.data, p)==key]
            if not matched or not max(matched,key=lambda p:read(p)["at"]).with_name("complete.json").exists():
                if enabled:
                    status, detail = idle("")
                    if status != "Watching":
                        return status, detail
                return "Review",name+" · interrupted or failed, retry manually"
            return idle(" · processed")
        if (w.data/"forecasts/sources"/key).exists():
            return idle(" · already seen")
        if not name.lower().startswith("elway") or f["modified_ns"]<=base["baseline"] or f["modified_ns"]>time.time_ns():
            return "Review",name+" · check filename or saved time"
        a=selected["activity"]
        if a["state"]!="ready":
            if a["state"]=="not_downloaded": prepare(w.inbox,{"activity":a})
            return "Attention","Kalshi activity · "+a["message"]
        if enabled:
            from elway_admission import workbook_is_current, load
            if not workbook_is_current(w.data, load(paths[f['id']])):
                return idle("")
        signature=(key,f["modified_ns"],f["id"],a["fingerprint"],a["id"])
        if signature!=self.pending:
            self.pending=signature
            return "Settling",name+" · confirming stable files"
        if not w.performance_config()["enabled"]:return "Attention","Performance unavailable"
        specs,actual=w.automatic_inputs(("forecast","activity"))
        if actual!={"forecast":f,"activity":a}:return "Waiting","Selection changed"
        # Existing refresh attempts include manual attempts and interrupted runs.
        for p in (w.data/"refreshes").glob("*/started.json"):
            if refresh_key(w.data, p)==key:return "Review",name+" · previous attempt, inspect before manual retry"
        if w.lock.locked() or w._writer_handle is not None:return "Busy","Waiting for NFL"
        with claim.open("x") as out:
            json.dump(dict(at=time.time(),name=name,activity=a["name"]),out)
        generate(specs,automatic_inputs=actual)
        return "Started",name+" · "+a["name"]

    def check(self, *, prepare, generate):
        try: status,note=self.tick(prepare=prepare,generate=generate)
        except Exception as exc:status,note="Attention",type(exc).__name__+" · inspect NFL Import & Refresh"
        self.latest=(time.time(),status,note)
        if not self.history or self.history[0][1:]!=self.latest[1:]:
            self.history=[self.latest]+self.history[:29]
            with (self.state/"events.log").open("a") as log:log.write(json.dumps(self.latest)+"\n")


def sent_count(items):
    return sum(not x.get("local_hold") and x.get("error")!="LocalHold" for x in items)


def ncaa_market_state(report, receipts):
    """Use the collector's per-game outcomes, issue sources and request receipts."""
    if not report or 'markets-0' not in receipts:
        return 'Review'
    if any(r.get('error') or r.get('local_hold') or r.get('status') != 200
           for r in receipts.values()):
        return 'Review'
    counts = report['counts']
    games = report['games']
    if (not report.get('finished') or Counter(g['book'] for g in games) != counts
            or any(type(v) is not int or v < 0 for v in counts.values())):
        return 'Review'
    if any(g.get('candidate_home_yes') not in receipts for g in games if g['book']=='observed'):
        return 'Review'
    failed = [g for g in games if g['book'] == 'failed']
    if any(g['book']=='source_incomplete' and g.get('schedule') not in report.get('blocked_schedules',[])
           for g in games):
        return 'Review'
    issues = [i for i in report['issues'] if i['source'].startswith(('KX','catalog','markets'))]
    if not failed and not issues:
        return 'OK'
    # Only exact, one-to-one empty books qualify. Never downgrade mixed failures.
    if not failed or len(issues) != len(failed):
        return 'Review'
    missing = {i['source'] for i in issues
               if i['reason']=='ValueError: missing resting bids' and i['source'].startswith('KXNCAAMBGAME-')}
    if len(missing) != len(issues) or missing != {g.get('candidate_home_yes') for g in failed}:
        return 'Review'
    if not missing.issubset(receipts) or not missing.issubset(report['markets']):
        return 'Review'
    if report.get('polling') and any(g.get('empty_checks') not in (1,2) for g in failed):
        return 'Review'
    return 'Quote gap'


def ncaa(rows,cut,support):
    archive=support/"NCAA-pilot-202612/archive"
    for d in sorted(archive.glob("20*"),reverse=True):
        if d.name[:15]<datetime.fromtimestamp(cut,timezone.utc).strftime("%Y%m%dT%H%M%S"):break
        t=stamp(read(d/"start.json")["started"])
        report=read(d/"report.json") if (d/"report.json").exists() else None
        for k,patterns in [("ESPN",["schedule-*"]),("NCAA Kalshi",["markets-*","KXNCAA*"])]:
            receipts={p.stem:read(p) for pat in patterns for p in d.glob(pat+".json")}
            requests=list(receipts.values())
            extras=[read(p) for pat in patterns for p in (d/'retries').glob(pat+'.json')]
            errors=Counter()
            if not report:errors["Incomplete run"]=1
            else:
                for i in report["issues"]:
                    market=i["source"].startswith(("KX","catalog","markets"))
                    if market==(k=="NCAA Kalshi"):errors[i["reason"][:100]]+=1
            failed=sum(bool(x.get("error")) for x in requests)
            if failed:errors["request failure"]=failed
            info=", ".join(f"{n} × {reason}" for reason,n in errors.items())
            if report and k=="NCAA Kalshi":info+=f' · {report["counts"].get("observed",0)} quotes, {report["counts"].get("deferred",0)} deferred, {report["counts"].get("unmatched",0)} unmatched'
            status="Review" if errors or not requests else "OK"
            if k=="NCAA Kalshi":
                status=ncaa_market_state(report,receipts)
            rows[k].append((t,sent_count(requests+extras),status,info.strip(" ·")))

def nfl(w,rows,cut):
    seen=set()
    for root in [w.data,w.comparison_store]:
        for folder,file,key in [("kalshi","response-*.json","NFL Kalshi"),("schedules","receipt.json","NFL.com")]:
            for d in (root/folder).glob("*"):
                if not d.is_dir() or d.stat().st_mtime<cut:continue
                t=stamp(read(d/"started.json")["started_at"])
                if t<cut:continue
                receipts=[]
                for p in d.glob(file):
                    raw=p.read_bytes()
                    fingerprint=hashlib.sha256(raw).hexdigest()
                    if folder=="kalshi" and fingerprint in seen:continue
                    seen.add(fingerprint)
                    receipts.append(json.loads(raw))
                errs=sum(bool(x.get("error")) or x.get("status",200)!=200 for x in receipts)
                ok=receipts and not errs and (folder=="schedules" or (d/"complete.json").exists())
                rows[key].append((t,sent_count(receipts),"OK" if ok else "Review",f"{errs} request errors · {d.name[:18]}"))
    perf=w.data/"performance"
    for p in (perf/"events").glob("*.json"):
        if p.stat().st_mtime<cut:continue
        event=read(p)
        if event["kind"] not in ("schedule","market") or stamp(event["at"])<cut:continue
        batch=[]
        for name,digest in event["payload"]["files"].items():
            if digest in seen or not (name=="receipt.json" or re.fullmatch(r"response-\d+\.json",name)):continue
            if not re.fullmatch("[a-f0-9]{64}",digest):raise ValueError("Invalid reference")
            item=read(perf/"blobs"/digest)
            seen.add(digest)
            batch.append(item)
        if batch:
            key="NFL.com" if event["kind"]=="schedule" else "NFL Kalshi"
            bad=any(x.get("error") or x.get("status",200)!=200 for x in batch)
            rows[key].append((stamp(event["at"]),sent_count(batch),"Review" if bad else "OK","Performance · "+p.stem))
    for path in (w.data/"refreshes").glob("*/started.json"):
        start=read(path)
        t=stamp(start["at"])
        fs=start.get("automatic_inputs",{})
        name=fs.get("forecast",{}).get("name","Manual selection")
        if 'elway_receipt' in start:
            receipt = start['elway_receipt']
            name = 'ELWAY All weeks · published ' + receipt['published'] + ' · observed ' + receipt['observed']
        for result in ("complete","partial","failed"):
            p=path.with_name(result+".json")
            if p.exists():
                data=read(p)
                perf=data.get("performance",{})
                ok=result=="complete" and not data.get("performance_errors") and perf.get("state")=="complete"
                note=data.get("error") or str(data.get("failures") or perf.get("message",""))
                rows["NFL refresh"].append((t,None,"Complete" if ok else "Review",name+" · "+note[:320]))
                break
        else:rows["NFL refresh"].append((t,None,"Running" if w.lock.locked() else "Interrupted",name))

def cooper(rows,support):
    home=support/"COOPER"
    h=read(home/"health/latest.json")
    rows["COOPER health"].append((stamp(h["checked"]),None,h["state"],h["note"]))
    scan=read(home/"imports/status.json")
    issues=sum(v.get("issues",0) for v in scan["sessions"].values())
    rows["COOPER import"].append((stamp(scan["checked"]),None,"Review" if issues else "OK",f"{issues} import issues"))
    hit=h.get('recovered')
    if hit and hit['day']==h['checked'][:10] and scan['sessions'].get(hit['session'],{}).get('status')=='ranges_complete':
        rows['COOPER'].append((stamp(hit['received']),None,'SAVED',
            f"Recovered · {hit['games']} games imported · original failure retained"))
    for f in (home/"attempts").glob("*/**/result.json"):
        if f.parent.name.startswith('advance'):continue
        r=read(f)
        if r.get("reason")=="day_unavailable" and h["state"]=="NO GAMES" and h["checked"][:10]==r["day"]:
            r.update(status="NO GAMES",reason="Date unavailable · ESPN has no scheduled games")
        rows["COOPER"].append((stamp(r["started"]),None,r["status"],r.get("reason") or "Scheduled browser capture"))

def mlb(w,rows,cut,cache,folder):
    prefix=datetime.fromtimestamp(cut,timezone.utc).strftime("%Y%m%dT%H%M%S")
    for key in list(cache):
        if key[:15]<prefix:del cache[key]
    for name in os.listdir(folder):
        if name[:15]<prefix or not name.endswith(".json"):continue
        if name not in cache:
            x=read(folder/name)
            cache[name]=(x["command"],stamp(x["completed_at"]["datetime_utc"]),x["provider_calls"],x["disposition"],x.get("failure_code"))
    for cmd,t,n,status,code in cache.values():
        key={"capture-prospective":"MLB prices","refresh-supporting":"MLB schedule + Kalshi","reconcile-outcomes":"MLB results"}.get(cmd)
        if key:rows[key].append((t,n,status,code or cmd))

from nfl_periodic_view import PLAN as PERIODIC, ops as scheduled_ops
PLAN={**PERIODIC,
 "ELWAY inbox":("Every minute",180),
 "NFL refresh":("New workbook or manual",0),
 "NFL.com":("With NFL refresh",0),
 "NFL Kalshi":("Refresh or comparison",0),
 "ESPN":("Hourly · :05",4800),
 "NCAA Kalshi":("Hourly · thin books up to 6h",4800),
 "COOPER":("Daily · 8 AM",DAY+1200),
 "COOPER import":("Every 5 min",900),
 "COOPER health":("Every 10 min + 8:30 AM",1200),
 "MLB schedule + Kalshi":("Hourly · :07",7500),
 "MLB prices":("Check every 30 sec",600),
 "MLB results":("Daily · from 4:07 AM",90000)}
JOB_HELP = {
    "NFL collector": "Coordinates the scheduled NFL checks. It decides which games need new prices or results, then updates reports when the data changes. A game can be due for a price check without a report needing an update.",
    "NFL schedule": "Checks NFL.com for matchups, kickoff times and game status. The collector uses these times to schedule price checks and stop collecting pregame prices at kickoff.",
    "NFL discovery": "Finds open Kalshi markets for NFL games due for a price check. It matches the teams and game date to the schedule so the prices job knows which contracts to look up.",
    "NFL prices": "Reads Kalshi bids and asks for matched NFL games. Checks become more frequent near kickoff. A valid quote from the final ten minutes can serve as the closing benchmark.",
    "NFL results": "Checks NFL.com for final scores and later corrections. Confirmed outcomes let Pops’ Edge score predictions and update performance reports. An unresolved game stays open for review.",
    "ELWAY inbox": "Watches the NFL folder in iCloud for a new ELWAY workbook and the latest Kalshi activity export. Both files must stay unchanged across two checks before an automatic refresh starts. Watching is normal between arrivals.",
    "NFL refresh": "Processes an ELWAY workbook and Kalshi activity export after an automatic or manual update. It rebuilds the Bet Sheet and updates performance comparisons. Open the history to see which workbook ran.",
    "NFL.com": "Summarizes NFL.com requests used by the Bet Sheet, comparisons and Performance. It includes scheduled checks shown separately under NFL schedule and NFL results, so adding those rows would double-count some calls.",
    "NFL Kalshi": "Counts Kalshi requests made during NFL refreshes and comparisons. Scheduled market searches and price checks appear under NFL discovery and NFL prices. Zero here can be normal between workbook updates.",
    "ESPN": "Retrieves the men’s college basketball schedule, team identities, tipoffs and scores. These records establish which games to look for on Kalshi and help verify days with no scheduled games.",
    "NCAA Kalshi": "Matches ESPN games with Kalshi markets and checks bids and asks. Limited quotes means some markets lack a usable two-sided price. Deferred games await a later check. Unmatched games have no confirmed market pair.",
    "COOPER": "Uses the dedicated Chrome profile to capture Silver Bulletin’s college basketball forecasts for today and available future dates. A missing date can mean no games today even when future forecasts are available.",
    "COOPER import": "Scans the iCloud inbox for saved forecast pages and checks the files and page ranges. A successful scan can include a separate import, so it does not prove that the morning browser capture worked.",
    "COOPER health": "Checks the morning capture, saved pages, future dates and delivery to the local iCloud folder. It flags missing or incomplete forecasts and can retry eligible interruptions. The import scan runs separately.",
    "MLB schedule + Kalshi": "Refreshes the baseball schedule and Kalshi market listings used to plan price collection. Unchanged means the check found no new information to save.",
    "MLB prices": "Checks whether a scheduled baseball price observation is due. It requests market prices only when needed. No due work means the job checked its schedule and had nothing to collect.",
    "MLB results": "Checks completed baseball games for official outcomes and corrections. These results support comparisons with previously saved forecasts and prices. Unchanged means no outcome update was needed.",
}


def job_help(key):
    description = JOB_HELP.get(key)
    if not description:
        return ""
    return (f'<details class="job-info"><summary aria-label="About {escape(key)}">'
            f'<span aria-hidden="true">i</span></summary><p>{escape(description)}</p></details>')


def summarize(events,now):
    recent=[e for e in events if 0<=now-e[0]<7*DAY and e[1]!=None]
    return [str(sum(e[1] for e in recent if now-e[0]<span)) if recent else '—' for span in (DAY,7*DAY)]

def registry_panel(support):
    from ncaa_maintenance import queue,CSV,sha
    pilot=support/"NCAA-pilot-202612"
    try:
        entries,pending=queue(pilot)
        items=''.join('<li>'+escape(r["location"] or r["name"])+' · ESPN '+escape(r["id"])+' · '+('identity conflict' if r["division"]=="conflict" else 'unregistered')+'</li>' for r in sorted(pending.values(),key=lambda r:r["name"]))
        latest=pilot/'maintenance/latest.json'
        run=read(latest) if latest.exists() else None
        info="Awaiting first check"
        if run:
            last=stamp(run["checked"])
            info='Last check '+fmt(last)
            if time.time()-last>26*3600:info+=' · Check overdue'
        path=max((pilot/'archive').glob('20*Z-*/report.json'))
        report=read(path)
        if report["registry_sha256"]!=sha((pilot/"collector"/CSV).read_bytes()):
            info+=' · Awaiting collector verification'
        elif time.time()-stamp(report["finished"])>4800:info+=' · Collection overdue'
        else:info+=' · Registry confirmed by collector'
        label=f"{len(pending)} to review" if pending else "No pending teams"
        cls="warn" if pending or "overdue" in info or "Awaiting" in info else "ok"
        history=[]
        for p in sorted((pilot/'maintenance').glob("*.json"),key=lambda p:p.stat().st_mtime,reverse=True):
            if re.fullmatch(r"[0-9a-f]{64}\.json",p.name):
                result=read(p)
                ids={t['id'] for t in result['teams']}
                names=', '.join(row['location'] for row in entries if row['espn_id'] in ids)
                history.append('<li>'+fmt(stamp(result["checked"]))+' · Added '+escape(names)+'</li>')
            if len(history)>=6:break
        log='<details><summary>Recent additions</summary><ol>'+''.join(history)+'</ol></details>' if history else ''
        return f'<article id="registry" style="padding:16px;margin:16px 0"><strong>NCAA team registry</strong> &nbsp; <span class="{cls}">{label}</span><div>{len(entries)} teams · Daily review at 6:30 a.m. CT</div><div>{escape(info)}</div><ol>{items}</ol>{log}</article>'
    except (OSError,ValueError,KeyError,TypeError,AttributeError,ImportError):
        return '<p id="registry" class="warn">NCAA team registry status unavailable. Check the Mini.</p>'


class Dashboard:
    def __init__(self,w,*,support,state,mlb_state):
        self.support,self.mlb_state=support,mlb_state
        self.watch=Watch(w,state)
        self.snapshot=({},[],0)
        self.cache={}
        self.kalshi_html=""

    def collect(self):
        w=self.watch.w
        cut=time.time()-7*DAY
        rows=defaultdict(list)
        issues=[]
        for func,args in [(scheduled_ops,(w.data,rows,cut)),(ncaa,(rows,cut,self.support)),(nfl,(w,rows,cut)),(cooper,(rows,self.support)),(mlb,(w,rows,cut,self.cache,self.mlb_state))]:
            try:func(*args)
            except Exception as exc:issues.append(func.__name__.upper()+" · incomplete records ("+type(exc).__name__+")")
        self.kalshi_html=kalshi_panel.build(w.data,self.support,time.time())
        self.snapshot=({k:sorted(v,key=lambda e:e[0],reverse=True) for k,v in rows.items()},issues,time.time())

    def render(self):
        from performance_reader import NAV_CSS, navigation
        rows,issues,at=self.snapshot
        rows=dict(rows)
        now=time.time()
        t,s,msg=self.watch.latest
        rows["ELWAY inbox"]=[(t,None,s,msg)]+[(a,None,b,c) for a,b,c in self.watch.history[1:]]
        body=[]
        for key,(schedule,limit) in PLAN.items():
            entries=rows.get(key,[])
            last,n,status,note=entries[0] if entries else (0,None,"Unknown","No recent record")
            if last and limit and now-last>limit: status="Overdue · "+status
            counts=summarize(entries,now)
            cls="ok" if status in ("OK","Watching","Complete","NO GAMES","success","unchanged","no-due-work","complete","captured") else "warn"
            if status=="Quote gap":
                cls="quote-gap"
                status="Limited quotes"
            history=''.join(f'<li>{fmt(a)} · {escape(b)} · {str(c)+" calls · " if c!=None else ""}{escape(d)}</li>' for a,c,b,d in entries[:30])
            body.append(f'<tr><td class="job-name"><details><summary>{key}</summary><ol>{history}</ol></details><small>{escape(note)}</small>{job_help(key)}</td><td><span class="{cls}">{escape(status)}</span></td><td>{fmt(last)}</td><td>{schedule}</td><td>{counts[0]}</td><td>{counts[1]}</td></tr>')
        alert=' · '.join(issues+(['Reading local archives…'] if not at else ['Snapshot overdue'] if now-at>360 else []))
        return ("""<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Operations | Pops’ Edge</title>
<style>"""+NAV_CSS+"""
body{font:15px/1.5 system-ui;color:#183653}main{max-width:1280px;margin:32px auto;padding:0 18px}h1{letter-spacing:-1px;margin:0}p,small{color:#526980}small{display:block;max-width:430px;margin:4px 0}article{overflow:auto;background:white;border:1px solid #dce4ec;border-radius:12px}table{width:100%;border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}th,td{padding:13px;text-align:left;border-bottom:1px solid #e4ebf1}th{color:white;background:#0b2341}td:not(:first-child),th{white-space:nowrap}td:nth-last-child(-n+2){text-align:right}summary{font-weight:700;cursor:pointer}ol{max-height:220px;overflow:auto;font-size:13px;max-width:430px;padding-left:24px}li{margin:6px 0}.quote-gap{color:#33516d;background:#edf3f7;padding:4px 8px;border-radius:6px}.ok,.warn{padding:4px 8px;border-radius:6px;font-weight:650}.ok{color:#086542;background:#e5f7ee}.warn{color:#884600;background:#fff1d7}a{color:#17614b}button{float:right;padding:9px 16px;background:white;border:1px solid #cbd7e2;border-radius:7px;cursor:pointer}
td.job-name{position:relative;min-width:215px;padding-right:44px}
.job-info>summary{position:absolute;top:8px;right:8px;display:grid;place-items:center;width:32px;height:32px;list-style:none;border-radius:50%;color:#365c78;cursor:pointer}
.job-info>summary::-webkit-details-marker{display:none}
.job-info>summary span{display:grid;place-items:center;box-sizing:border-box;width:18px;height:18px;border:1.5px solid currentColor;border-radius:50%;font:700 14px/1 Georgia,serif}
.job-info>summary:hover,.job-info>summary:focus-visible{background:#e8f1f7;color:#123e63}
.job-info>summary:focus-visible{outline:2px solid #17614b;outline-offset:1px}
.job-info[open]>summary span{background:#17614b;border-color:#17614b;color:white}
.job-info>p{box-sizing:border-box;contain:inline-size;max-width:430px;margin:9px 0 2px;padding:10px 12px;color:#183653;background:#eef5fa;border-left:3px solid #487797;border-radius:0 6px 6px 0;line-height:1.55}
@media(pointer:coarse){.job-info>summary{width:42px;height:42px;top:3px;right:2px}}
</style><body class=pe-site>"""+navigation('operations', 'operations')+"""<main>
<button onclick="location.reload()">Refresh view</button><h1>Operations</h1><p>Mac Mini · Central time · Snapshot """+fmt(at)+""" · Select a name for recent attempts or ⓘ for a job description.</p>"""+('<p class=warn>'+escape(alert)+'</p>' if alert else '')+edge_health.section(rows,issues,at,PLAN,home=self.support/'operations-health')+"""
"""+self.kalshi_html+registry_panel(self.support)+"""<article><table><thead><tr><th>Source / job</th><th>Latest status</th><th>Last record</th><th>Schedule</th><th>Calls · 24h</th><th>7 days</th></tr></thead><tbody>"""+''.join(body)+"""</tbody></table></article>
<p>Recorded requests only. NFL.com includes scheduled checks. The NFL schedule and results rows detail those checks separately. NFL Kalshi excludes the scheduled discovery and price rows. MLB totals use job records. COOPER browser traffic and local checks are unmetered. A dash means no count available. Windows may include partial history.</p>
<p>ELWAY uses the newest saved workbook and Kalshi activity export in iCloud Drive / PopsEdge / Downloads / NFL. Two stable checks are required. For failed or interrupted imports, inspect <a href="/#accounting">Import &amp; Refresh</a> before retrying. COOPER import checks run every five minutes.</p>
<p>Snapshot collected every two minutes. Reloading this page makes no provider requests.</p></main></body></html>""").encode()
