"""Phase 3C.1. Local, read-only observers. Only fixed wording may leave the Mini."""
import hashlib, json, re, sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
ET = ZoneInfo("America/New_York")
OPS = {"Reader","Snapshot","NFL collector","NFL schedule","NFL discovery","NFL prices",
       "NFL results","ELWAY inbox","NFL refresh","NFL.com","NFL Kalshi","ESPN",
       "NCAA Kalshi","COOPER","COOPER import","COOPER health"}
SINGLE = {"Reader restart","Monitor start","NFL report cache"}
ACTIONS = SINGLE | {"NFL writer","NCAA writer","NFL public read","NCAA market read",
                    "ESPN schedule","Notification"}
BASE = datetime.fromisoformat("2026-12-22T18:25:00-05:00").timestamp()
STOP = datetime(2027,1,12,tzinfo=CT).timestamp()
TRAVEL_STOP = datetime(2027,2,2,tzinfo=CT).timestamp()


def elway_due(now):
    local_time = datetime.fromtimestamp(now, CT)
    return max(slot.timestamp()
               for day in (local_time, local_time-timedelta(days=1))
               for hour in (8,12,16,20)
               for slot in [day.replace(hour=hour, minute=37, second=0, microsecond=0)]
               if slot.timestamp() <= now-900)

DAY = 86400

def require(test):
    if not test:
        raise ValueError("Unverified receipt")

def stamp(s):
    d = datetime.fromisoformat(s)
    require(d.tzinfo is not None)
    return d.timestamp()

def local(t):
    return datetime.fromtimestamp(t,CT).strftime("%b %d, %I:%M %p CT")

def raw(path):
    require(not path.is_symlink() and path.stat().st_size < 24_000_000)
    return path.read_bytes()

def read(path):
    return json.loads(raw(path))

def digest(data):
    return hashlib.sha256(data).hexdigest()

def espn_pending(root,row,checked,now):
    # Operations calls an unfinished report Review. Require the matching
    # start receipt, no request errors and a bounded grace for that run.
    if len(row)!=3 or row[:2]!=['Attention','Review']:return False
    t=row[2]
    if not (0<=checked-t<=now-t):return False
    prefix=datetime.fromtimestamp(t,ZoneInfo('UTC')).strftime('%Y%m%dT%H%M%SZ-')
    folders=list((root/'NCAA-pilot-202612/archive').glob(prefix+'*'))
    if len(folders)!=1 or folders[0].is_symlink():return False
    folder=folders[0]
    if stamp(read(folder/'start.json')['started'])!=t:return False
    requests=list(folder.glob('schedule-*.json'))
    for path in requests:
        r=read(path)
        if r.get('error') or r.get('status',200)!=200:return False
    report=folder/'report.json'
    if not report.exists():return now-t<240
    # The phone observer can run after completion but before the next
    # Operations refresh. Defer only a demonstrably superseded review.
    doc=read(report)
    return (bool(requests) and checked<stamp(doc['finished'])<=now and
            not any(not i['source'].startswith(('KX','catalog','markets')) for i in doc['issues']))

def health(root,now,handled=False):
    data = read(root/"operations-health/status.json")
    require(0 <= now-data["checked"] <= 660 and not data.get("investigation_failed"))
    active, rows = data["active"], data["rows"]
    diagnoses = data["diagnoses"]
    urgent = {key for d in diagnoses.values() if d["urgent"] and set(d["keys"]) <= OPS
              for key in d["keys"]}
    result = {}
    for name in OPS:
        row = rows.get(name)
        if handled and name in ("COOPER","COOPER health") and row and row[1] in (
                "REVIEW","needs_review","review_unconfirmed","FAILED","LOCAL ONLY","PREDICTIONS PENDING"):
            continue
        group = "COOPER" if name in {"COOPER","COOPER health"} else name
        if name in active:
            if name=='ESPN' and row:
                try:
                    if espn_pending(root,row,data['checked'],now):
                        result[name]=None
                        continue
                except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
                    pass  # Unconfirmed progress cannot suppress a review.
            age = data["checked"]-active[name]["start"]
            require(age >= 0)
            if row and row[0] in ("Attention","Unknown") and (age >= 240 or name in urgent or name=="Reader"):
                result[group] = ("Capture or health check needs review. Inspect the dated receipt and forecast coverage."
                                 if group == "COOPER" else "Review the latest check in Operations.")
            else:
                result.setdefault(group,None)  # Absence of a fresh check is not a recovery.
        elif not row or not (row[0]=="Healthy" or (name=="NCAA Kalshi" and row[:2]==["Limited","Missing resting bids"])):
            result.setdefault(group,None)
    return result

def watchdog(root,now):
    require(0 <= now-read(root/"recovery-3a/watch.json")["checked"] <= 360)
    return {}

def registry(root,now):
    base = root/"NCAA-pilot-202612"
    info = read(base/"maintenance/latest.json")
    t = stamp(info["checked"])
    today = datetime.fromtimestamp(now,CT)
    due = today.replace(hour=6,minute=30,second=0,microsecond=0)
    if today < due+timedelta(minutes=15):
        due -= timedelta(days=1)
    require(due.timestamp()-90 <= t <= now)
    pending = info["pending"]
    require(isinstance(pending,list))
    ids = sorted({x["id"] for x in pending})
    require(all(isinstance(i,str) and i.isdigit() for i in ids) and len(ids)==len(pending))
    current = digest(raw(base/"collector/ncaa_teams_2026_27.csv"))
    require(info["current"]==current)
    result = {}
    if ids:
        result["NCAA team review"] = (f"{len(ids)} team record(s) need identity review. Check the registry.",
                                      digest(json.dumps(ids).encode()))
    if info["observed"]!=current:
        result["NCAA registry adoption"] = "The saved check did not confirm the current registry. Review the latest hourly report."
    return result

def repairs(root,now):
    path = root/"recovery-3a/events.sqlite"
    require(path.is_file() and not path.is_symlink())
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        rows = db.execute("SELECT at,action,result FROM log WHERE at>? ORDER BY id",(now-DAY,)).fetchall()
    result = {}
    for action in ACTIONS:
        found = [(at,r) for at,a,r in rows if a==action and r not in ("Paused","Skipped","Writer active")]
        require(all(at<=now for at,r in found))
        failures = sum(at>now-3600 and (r in ("Failed","Unverified") or
                       (r=="Running" and at<now-600)) for at,r in found)
        exhausted = failures >= (1 if action in SINGLE else 2 if action=="Notification" else 3)
        if exhausted or len(found)>=5:
            result[action] = (("Failed or unverified recovery. " if exhausted else "Repeated recovery attempts. ")
                              +"Check the recovery journal.", "failure" if exhausted else "repeated")
    return result

def validated(folder, start, now):
    doc = read(folder/"report.json")
    data = raw(folder/"capture.json")
    require(doc["authority"]=="shadow-only" and digest(data)==doc["capture_sha256"])
    snapshot = json.loads(data)["snapshot"]
    pub = stamp(doc["published"])
    observed = stamp(doc["observed"])
    require(BASE <= pub <= observed <= stamp(doc["finished"]) <= now and start <= observed)
    require(stamp(doc["baseline_published"])==BASE and stamp(snapshot["observed"])==observed)
    require(snapshot["selection"]=="All weeks" and type(doc["games"]) is int
            and 0 < doc["games"] <= 48 and len(snapshot["table"])==doc["games"]+1)
    lines = [s.strip() for s in snapshot["text"].splitlines() if s.strip().startswith("Updated ")]
    require(len(lines)==1)
    date = datetime.fromtimestamp(pub,ET)
    require(lines[0] == date.strftime("Updated %B %-d, %Y at %-I:%M %p %Z"))
    status = doc.get("since_previous",doc["status"])
    require(status in ("unchanged","revision","timestamp-only"))
    require((pub == BASE and doc["status"]=="unchanged") or
            (pub>BASE and doc["status"] in ("revision","timestamp-only")))
    return pub,doc["games"],status

def shadow(root,now,publications):
    directory = root/"ELWAY-shadow"
    require(directory.is_dir())
    travel = directory/'travel-through-feb1.json'
    extended = travel.exists() or travel.is_symlink()
    if extended:
        require(not travel.is_symlink() and read(travel)==dict(stop=TRAVEL_STOP))
    latest = 0
    bad = False
    for folder in sorted(directory.glob("20*")):
        if not folder.is_dir(): continue
        try:
            require(not folder.is_symlink())
            start = stamp(read(folder/"started.json")["start"])
            require(start <= now)
            if not (folder/"report.json").exists():
                if (folder/"failed.json").exists() or now-start>600:
                    bad = True
                continue
            require(not (folder/"failed.json").exists())
            pub,count,status = validated(folder,start,now)
            latest = max(start,latest)
            bad = False
            if pub > BASE:
                label = {"revision":"Forecasts or coverage changed","timestamp-only":"Timestamp only",
                         "unchanged":"Same as the preceding capture"}[status]
                publications.setdefault(str(pub),f"{local(pub)} • {count} games. {label}. Check ELWAY inbox for import and comparison status.")
        except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError,AttributeError):
            bad = True
    if now >= (TRAVEL_STOP if extended else STOP):
        return {"ELWAY shadow":None} if bad else {}
    due = elway_due(now)
    if bad or latest < due-60:
        return {"ELWAY shadow":"A scheduled check is missing, failed or unverified. Check the Mini. Publication status is uncertain."}
    return {}

def fresh():
    return dict(version=1,mode="unpaired",open={},events={},history=[],seq=0,checked=0)

def record(s,now,title,result):
    s["history"] = [[now,title,result]] + s["history"][:99]

def queue(s,now,title,message,key=None):
    s["seq"] += 1
    key = key or f'e{s["seq"]}'
    s["events"].setdefault(key,dict(title=title,message=message,result="pending",
                                    tries=0,due=now,created=now))
    return key

def cooper_import(home,day,h,latest,now):
    """Require a single completed import and corroborating recovery evidence."""
    store=home/'imports'
    doc=read(store/'status.json')
    sessions=doc['sessions']
    names=[s for s in sessions if s.startswith(day)]
    if len(names)!=1:return
    name=names[0]
    require(re.fullmatch(day+r'-[a-f0-9]{10}',name) and not (store/name).is_symlink())
    item=sessions[name]
    if item.get('status')!='ranges_complete' or item.get('issues')!=0:return
    r=read(store/name/'latest.json')
    n=item['games']
    require(type(n)==int and 0<n<=500 and r['session']==name and r['unique_games']==n and
            r['status']=='ranges_complete' and not r['issues'] and not r['missing'] and
            len(r['files'])==len(r['pages'])==len(r['receipts']) and set(r['files'].values())==set(r['receipts']))
    times=[stamp(v['received']) for v in r['receipts'].values()]
    require(times and all(datetime.fromtimestamp(t,CT).date().isoformat()==day for t in times))
    received=max(times)
    require(datetime.fromtimestamp(received,CT).date().isoformat()==day and
            received<=stamp(r['scanned'])<=now and 0<=now-stamp(doc['checked'])<=900)
    if latest.get('original_failure') and latest.get('session')==name and latest.get('games')==n:
        return n,'Automatic delivery recovery'
    hit=h.get('recovered')
    if not hit:return
    require(hit['day']==day and hit['session']==name and hit['games']==n and
            stamp(hit['received'])==received and received<=stamp(h['checked'])<=now)
    return n,('Automatic recovery' if latest.get('retry') and latest.get('session')==name else 'Separate import')

def cooper_reason(m):
    d=m.get('diagnostic',{})
    if m.get('reason')=='TimeoutError':
        view=m.get('at_failure') or {}
        if view.get('date')==m.get('day') and view.get('rows')==0 and view.get('range'):
            return 'Selected date showed no rows with a stale range at timeout'
        if d.get('stage')=='page_range' and view.get('rows'):
            return 'Page transition unconfirmed at timeout'
        return {'first_row':'Timed out waiting for the first table row',
                'page_range':'Timed out verifying a page range',
                'next_page':'Timed out opening the next page'}.get(d.get('stage'),'Browser timed out')
    return {'delivery_interruption':'File delivery interrupted','network_interruption':'Connection interrupted',
            'inbox_unavailable':'Import folder unavailable','day_unavailable':'Date unavailable',
            'terminal_unconfirmed':'Last page unconfirmed'}.get(m.get('reason') or m.get('warning'),'Capture needs review')

def cooper(s,root,now):
    """Observe dated COOPER receipts independently of the broad Operations incident."""
    home=root/'COOPER'
    t=datetime.fromtimestamp(now,CT)
    day=t.date().isoformat()
    label=t.strftime('%b %d')
    base=home/'attempts'/day
    if not (base/'result.json').exists():return False
    require(not base.is_symlink())
    chain=[]
    for i,folder in enumerate((base,base/'retry1',base/'retry2')):
        p=folder/'result.json'
        if not p.exists():break
        require(not folder.is_symlink())
        m=read(p)
        require(m['day']==day and m.get('retry',0)==i and
                datetime.fromtimestamp(stamp(m['started']),CT).date().isoformat()==day and
                stamp(m['started'])<=stamp(m['finished'])<=now)
        if chain:
            require(stamp(chain[-1]['finished'])<=stamp(m['started']))
            if 'prior_sha256' in m:require(m['prior_sha256']==digest(raw(previous)))
        chain.append(m)
        previous=p
        if (folder/'delivery-result.json').exists():
            delivered=read(folder/'delivery-result.json')
            require(delivered['day']==day and delivered['original_digest']==digest(raw(p))
                    and delivered['status']=='saved_locally' and delivered['original_failure']==m['reason'])
            chain.append(delivered)
            break
    first,last=chain[0],chain[-1]
    h=read(home/'health/latest.json') if (home/'health/latest.json').exists() else {}
    if h and (not 0<=now-stamp(h['checked'])<=1200 or stamp(h['checked'])<stamp(first['finished'])):h={}
    prefix='cooper/'+day+'/'
    def emit(key,title,body):
        ident=prefix+key
        if ident not in s['events']:queue(s,now,'COOPER · '+title,label+' · '+body,ident)
    def retire(*keys):
        for k in keys:
            old=s['events'].get(prefix+k)
            if old and old['result']=='pending':old['result']='superseded'
    failed=first['status'] in ('needs_review','review_unconfirmed')
    if first.get('reason')=='day_unavailable' and (not h or h.get('state')=='NO GAMES'):failed=False
    future=dict(last.get('future',{}))
    initial_gaps={k for k,v in future.items() if v.get('error') or v.get('rejected')}
    restored=set()
    prior=previous
    for i in (1,2):
        p=base/f'advance{i}'/'result.json'
        if not p.exists():break
        a=read(p)
        require(a['day']==day and stamp(a['finished'])<=now and set(a.get('future',{}))<=set(future))
        require(a['prior_sha256']==digest(raw(prior)))
        prior=p
        for target,v in a.get('future',{}).items():
            if not v.get('error') and not v.get('rejected'):
                dt=datetime.strptime(target,'%Y-%m-%d')
                require(dt.date()>t.date() and dt.date().isoformat()==target)
                require(digest(raw(p.parent/'future'/target/'snapshot.json'))==v['sha256'])
                restored.add(target)
        future.update(a.get('future',{}))
    gaps=[]
    for date,entry in sorted(future.items()):
        if entry.get('error') or entry.get('rejected'):
            dt=datetime.strptime(date,'%Y-%m-%d')
            require(dt.date()>t.date())
            gaps.append(dt.strftime('%b %d'))
    warning=bool(gaps or last.get('window_error') or
                (h.get('state')=='REVIEW' and 'future forecast coverage' in h.get('note','').lower()))
    detail='Forecasts need review for '+', '.join(gaps[:6])+'.' if gaps else 'Future forecast coverage needs review.'
    recovered=None
    if failed and (h.get('recovered') or last.get('original_failure')):
        recovered=cooper_import(home,day,h,last,now)
    if recovered:
        require(stamp(first['finished'])<=stamp(h['recovered']['received']) if h.get('recovered') else last.get('original_failure'))
        count,method=recovered
        retire('failure','escalation')
        emit('recovered','Recovered',f'{cooper_reason(first)}. {method} verified. {count} games imported.'+
             (' '+detail if warning and prefix+'future' not in s['events'] else ''))
        if warning:s['cooper_warning_in_summary']=day
    elif failed and prefix+'recovered' not in s['events']:
        count=first.get('games')
        amount=f'{count} games captured. ' if type(count)==int and 0<count<=500 else ''
        emit('failure','Collection failed',cooper_reason(first)+'. '+amount+'Import unconfirmed. Check Operations.')
        terminal=last['status'] in ('needs_review','review_unconfirmed')
        if (terminal and (last.get('retry')==2 or t.hour>=9)) or (
            not terminal and t.hour>=9 and now-stamp(last['finished'])>=900 and h.get('state') in ('FAILED','REVIEW','INCOMPLETE')):
            emit('escalation','Action needed',cooper_reason(last if terminal else first)+'. '+
                 ('Both retries failed.' if terminal and last.get('retry')==2 else 'Morning retry window ended.')+
                 ' No verified recovery. Check Operations.')
    if warning and s.get('cooper_warning_in_summary')!=day:
        emit('future','Future coverage',detail)
    if initial_gaps and initial_gaps<=restored and not warning and h.get('state') in ('SAVED','NO GAMES') and stamp(h['checked'])>=stamp(a['finished']):
        retire('future')
        emit('advance-restored','Future coverage restored','Automatic retry restored the missing future forecasts.')
    return failed or warning or bool(recovered) or bool(restored)

def observe(s,root,now):
    pubs = {}
    problems = []
    try:
        handled=cooper(s,root,now)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,IndexError,OverflowError):
        handled=False
        problems.append("COOPER receipts")
        day=datetime.fromtimestamp(now,CT).date().isoformat()
        k='cooper/'+day+'/invalid'
        if k not in s['events']:
            queue(s,now,"COOPER · Check unavailable","Could not verify today's receipts. Check Operations.",k)
    if handled and not s.get("cooper_migrated"):
        s["cooper_migrated"]=True
        previous=s["open"].pop("Operations/COOPER",None)
        if previous:
            event=s["events"][previous["event"]]
            if event["result"]=="pending":event["result"]="superseded"
    for source,fn in (("Operations",health),("Watchdog",watchdog),("NCAA maintenance",registry),
                      ("Recovery",repairs),("ELWAY pilot",lambda r,t:shadow(r,t,pubs))):
        try:
            issues = health(root,now,handled) if source=="Operations" else fn(root,now)
        except (OSError,sqlite3.Error,TypeError,KeyError,ValueError,AttributeError,IndexError,OverflowError):
            issues = {"check unavailable":"The local status is missing, stale or invalid. Inspect the Mini."}
            problems.append(source)

        prefix = source+"/"
        keys = {k[len(prefix):] for k in s["open"] if k.startswith(prefix)} | set(issues)
        for name in sorted(keys):
            k = prefix+name
            item = s["open"].get(k)
            detail = issues.get(name)
            if name=="check unavailable":
                title = source+" check"
            else:
                title = name
            if detail is None:
                if name in issues or source in problems or not item: continue
                old = s["events"][item["event"]]
                if old["result"]=="accepted" and k not in ("Operations/COOPER","Operations/COOPER import"):
                    message = ("Recovery threshold cleared. Check Operations for current service health."
                               if source=="Recovery" else "The local check is available again."
                               if name=="check unavailable" else "The reported condition has cleared. Historical gaps remain.")
                    queue(s,now,"Cleared · "+title,message)
                elif old["result"]=="pending":
                    old["result"]="superseded"
                del s["open"][k]
                continue
            msg,signature = detail if isinstance(detail,tuple) else (detail,"active")
            if item:
                if item["signature"]==signature or (item["signature"]=="failure" and signature=="repeated"):
                    continue
                previous = s["events"][item["event"]]
                if previous["result"]=="pending": previous["result"]="superseded"
            event = queue(s,now,"Review · "+title,msg)
            s["open"][k] = dict(event=event,signature=signature)
    for pub,msg in sorted(pubs.items()):
        key = "publication/"+pub
        if key not in s["events"]:
            queue(s,now,"ELWAY publication",msg,key)
    s["checked"] = now
    keep = {i["event"] for i in s["open"].values()}
    s["events"] = {k:e for k,e in s["events"].items() if k in keep or k.startswith("publication/")
                   or e["result"]=="pending" or e["created"]>now-31*DAY}

def schedule_test(s,now):
    for e in s["events"].values():
        if e["title"]=="Connection test" and e["result"]=="pending": e["result"]="superseded"
    s["mode"]="testing"
    s["test"]=queue(s,now+120,"Connection test",
                    "The Mac Mini sent this test directly. Confirm that it reached your phone.")
    s.pop("retry_after",None)

def deliver(s,now,send,persist):
    for e in s["events"].values():
        if e["result"]=="sending":
            e["result"]="unknown"
            record(s,now,e["title"],"unknown")
    if s["mode"] not in ("testing","active") or s.get("retry_after",0)>now: return
    testing = s["mode"]=="testing"
    if testing and s["events"][s["test"]]["result"]!="pending":
        s["mode"]="test needs review"
        return
    due = [(key,e) for key,e in s["events"].items() if e["result"]=="pending"
           and e["due"]<=now and (not testing or key==s["test"])]
    due.sort(key=lambda pair:(not pair[0].startswith("publication/"),pair[1]["created"]))
    for key,e in due[:3]:
        e["result"]="sending"
        e["tries"]+=1
        persist(s)  # A crash after this point is ambiguous. Never blindly replay it.
        result = send("send",dict(title="Pops’ Edge · "+e["title"],message=e["message"]))
        if result not in ("accepted","rejected","retry","locked"): result="unknown"
        e["result"]=result
        record(s,now,e["title"],result)
        if result=="accepted":
            if testing:
                s["mode"]="active"
                return
            continue
        if result=="locked":
            e.update(result="pending",tries=e["tries"]-1)
            s["retry_after"]=now+300
        elif result=="retry" and e["tries"]<3:
            s["retry_after"]=e["due"]=now+(60 if e["tries"]==1 else 300)
            e["result"]="pending"
        elif result=="rejected":
            s["mode"]="rejected"
        else:
            if result=="retry": e["result"]="exhausted"
            if testing: s["mode"]="test needs review"
            s["retry_after"]=now+300
        return

def summary(s):
    print("Pops’ Edge phone alerts —",s["mode"])
    print("Last observation:",local(s["checked"]) if s["checked"] else "pending")
    print("Open:",", ".join(s["open"]) or "none")
    for e in s["events"].values():
        if e["result"] not in ("superseded","accepted"):
            print(e["title"],e["result"],"attempts",e["tries"])
    for t,title,result in s["history"][:12]:
        print(local(t),title,result)
    print("Accepted means Pushover queued the message. Verify receipt on your phone.")
