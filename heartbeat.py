"""Independent heartbeat. Only evidence of advancing local monitoring permits an empty ping."""
import json
import os
from pathlib import Path
import tempfile
import time
from datetime import datetime
from zoneinfo import ZoneInfo

SOURCES = {"Operations":("operations-health/status.json",360),
           "Watchdog":("recovery-3a/watch.json",180),
           "Phone monitor":("phone-alerts/state.json",150)}
CT = ZoneInfo("America/Chicago")

def initial():
    return dict(version=1, paired=False, checked=0, accepted=0, attempts=0, sent={},
                last_attempt=0, next_try=0, history=[], reason="Not paired", successes=0)

def save(state,path):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(state,f,allow_nan=False,sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name,path)

def load(path):
    if not path.exists():
        return initial()
    d=json.loads(path.read_bytes())
    if d["version"]!=1 or type(d["paired"]) is not bool:
        raise ValueError("Unknown configuration")
    return d

def samples(root,now):
    seen={}
    for name,(file,max_age) in SOURCES.items():
        p=root/file
        try:
            if p.is_symlink() or p.parent.is_symlink() or p.stat().st_size>4_000_000:
                raise ValueError()
            d=json.loads(p.read_bytes())
            t=d["checked"]
            if type(t) not in (float,int) or not 0<=now-t<=max_age:
                raise ValueError()
            if name=="Operations":
                if (type(d["sequence"]) is not int or d["sequence"]<1 or
                    not isinstance(d["rows"],dict) or "Reader" not in d["rows"]
                    or not isinstance(d["active"],dict)):
                    raise ValueError()
            if name=="Phone monitor":
                if d["version"]!=1 or d["mode"] not in ("active","testing","paused"):
                    raise ValueError()
            seen[name]=t
        except (OSError,ValueError,KeyError,TypeError,OverflowError):
            return {},name+" missing, stale or invalid"
    return seen,""

def evaluate(s,root,now,send,persist):
    if now<s["checked"]:
        return "Local clock moved backwards"
    s["checked"]=now
    seen,problem=samples(root,now)
    if problem: return problem
    if not s["paired"]: return "Ready for private pairing"
    if s.get("hold_until",0)>now: return "Planned silence test"
    if now<s["next_try"]: return "Waiting before another attempt"
    if any(seen[k]<=s["sent"].get(k,0) for k in SOURCES):
        return "Waiting for new local observations"
    if now-s["last_attempt"]<60: return "Waiting before another attempt"
    if s["accepted"] and now-s["accepted"]<270: return "Between heartbeats"
    # Persist attempt first. A crash must never be interpreted as success.
    s["attempts"]+=1
    s.update(last_attempt=now,next_try=now+60,reason="Attempt unconfirmed")
    persist(s)
    rc=send("tick")
    if rc not in ("accepted","keychain","temporary","limited","invalid","rejected"):
        rc="unconfirmed"
    s["history"]=([[now,rc]]+s["history"])[:48]
    if rc=="accepted":
        s.update(accepted=now,sent=seen,successes=s["successes"]+1,next_try=0)
        return "Healthchecks accepted the heartbeat"
    if rc in ("invalid","rejected","limited"):
        s["next_try"]=now+300
    return "No confirmation: "+rc

def tick(s,root,now,send,persist):
    s["reason"]=evaluate(s,root,now,send,persist)
    persist(s)

def clock(t):
    return datetime.fromtimestamp(t,CT).strftime("%b %d, %I:%M:%S %p CT") if t else "none"

def status(s):
    print("Pops’ Edge • independent heartbeat")
    print("Configured:", "yes" if s["paired"] else "no")
    print("Last evaluation:",clock(s["checked"]), "•",s["reason"])
    print("Last accepted:",clock(s["accepted"]), "•",s["successes"],"accepted in",s["attempts"],"attempts")
    if s.get("hold_until",0)>time.time(): print("Silence test ends",clock(s["hold_until"]))
    for at,result in s["history"][:5]: print(clock(at),result)
