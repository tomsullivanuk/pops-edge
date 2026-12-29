"""Offline receipt and delivery tests. No real Keychain writes or notification traffic."""
import unittest, tempfile, sys, json, sqlite3
from pathlib import Path
from unittest.mock import Mock

import phone_alerts as a

T = a.stamp("2026-12-26T17:05:00-06:00")
PUB = T-3600
class Tests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r=Path(tmp.name)
        self.s=a.fresh()
        self.h=dict(checked=T,active={},diagnoses={},rows={k:["Healthy","",T] for k in a.OPS})
        self.health()
        self.put("recovery-3a/watch.json",dict(checked=T))
        self.csv=self.r/"NCAA-pilot-202612/collector/ncaa_teams_2026_27.csv"
        self.csv.parent.mkdir(parents=True)
        self.csv.write_bytes(b"synthetic")
        self.hash=a.digest(self.csv.read_bytes())
        self.registry([])
        self.db=sqlite3.connect(self.r/"recovery-3a/events.sqlite")
        self.addCleanup(self.db.close)
        self.db.execute("create table log(id integer primary key, at real, action text, result text)")
        self.capture(a.BASE,"unchanged")
    def put(self,n,v):
        f=self.r/n
        f.parent.mkdir(parents=True,exist_ok=True)
        f.write_text(json.dumps(v))
    def health(self):self.put("operations-health/status.json",self.h)
    def registry(self,items):
        self.put("NCAA-pilot-202612/maintenance/latest.json",dict(
            current=self.hash,observed=self.hash,pending=items,checked="2026-12-26T06:30:00-06:00"))
    def capture(self,t,status="revision",suffix="b"):
        folder="ELWAY-shadow/2026"+suffix+"/"
        d=a.datetime.fromtimestamp(t,a.ET)
        observed="2026-12-26T16:37:07-06:00"
        self.put(folder+"started.json",dict(start="2026-12-26T16:37:01-06:00"))
        self.put(folder+"capture.json",dict(snapshot=dict(observed=observed,selection="All weeks",
            text=d.strftime("Updated %B %-d, %Y at %-I:%M %p %Z"),table=[[],[]],html="SECRET")))
        doc=dict(authority="shadow-only",published=d.isoformat(),observed=observed,finished=observed,
                 capture_sha256=a.digest((self.r/folder/"capture.json").read_bytes()),games=1,
                 baseline_published="2026-12-22T18:25:00-05:00",status=status)
        self.put(folder+"report.json",doc)
        return folder,doc
    def observe(self,t=T):
        a.observe(self.s,self.r,t)
        return set(self.s["open"])
    def dispatch(self,result="accepted",now=T):
        sender=Mock(return_value=result)
        a.deliver(self.s,now,sender,lambda s:None)
        return sender
    def start(self):
        self.s["mode"]="active"
        return self.s["events"][a.queue(self.s,T,"Test","test")]
    def incident(self,name,age=300):
        self.h["active"][name]={"start":T-age}
        self.h["rows"][name]=["Attention","SECRET",T]
        self.health()
    def repair(self,name,count,result="Failed"):
        self.db.executemany("insert into log(at,action,result) values(?,?,?)",[(T-1,name,result)]*count)
        self.db.commit()
    def test_healthy(self):
        self.assertFalse(self.observe())
        self.assertFalse(self.s["events"])
    def test_mlb_excluded(self):
        self.incident("MLB prices")
        self.h["diagnoses"]["combined"]=dict(urgent=True,keys=["MLB prices","ESPN"])
        self.incident("ESPN",10)
        self.repair("MLB",8)
        self.observe()
        self.assertFalse(self.s["events"])
    def test_limited(self):
        self.h["rows"]["NCAA Kalshi"]=["Limited","Missing resting bids",T]
        self.health()
        self.assertFalse(self.observe())
    def test_group_unchanged_redacted(self):
        self.incident("COOPER")
        self.incident("COOPER health")
        self.assertEqual(self.observe(),{"Operations/COOPER"})
        self.observe()
        self.assertEqual(len(self.s["events"]),1)
        self.assertNotIn("SECRET",json.dumps(self.s))
    def test_immediate(self):
        self.incident("Reader",0)
        self.assertIn("Operations/Reader",self.observe())
    def test_transient_not_sent(self):
        self.incident("ESPN",59)
        self.observe()
        self.assertFalse(self.s["events"])
    def test_clear_once_after_restart(self):
        self.s["mode"]="active"
        self.incident("Reader")
        self.observe()
        self.assertEqual(self.dispatch().call_count,1)
        self.s=json.loads(json.dumps(self.s))
        self.observe()
        self.assertFalse(self.dispatch().called)
        self.h["active"]={}
        self.h["rows"]["Reader"]=["Healthy","",T]
        self.health()
        self.observe()
        self.assertEqual(self.dispatch().call_count,1)
        self.observe()
        self.assertFalse(self.dispatch().called)
    def test_no_generic_cooper_clear(self):
        self.s["mode"]="active"
        self.incident("COOPER")
        self.observe()
        self.assertEqual(self.dispatch().call_count,1)
        self.s=json.loads(json.dumps(self.s))
        self.observe()
        self.assertFalse(self.dispatch().called)
        self.h["active"]={}
        self.h["rows"]["COOPER"]=["Healthy","",T]
        self.health()
        self.observe()
        self.assertFalse(self.dispatch().called)
        self.observe()
        self.assertFalse(self.dispatch().called)
    def test_overdue_does_not_resolve(self):
        self.incident("Reader")
        self.observe()
        self.h["checked"]=T-661
        self.health()
        self.assertEqual(self.observe(),{"Operations/Reader","Operations/check unavailable"})
    def test_missing_rows_do_not_resolve(self):
        self.incident("ESPN")
        self.observe()
        self.h["rows"]={}
        self.health()
        self.assertIn("Operations/ESPN",self.observe())
    def test_repeated(self):
        self.repair("Reader restart",1,"Responding")
        self.assertFalse(self.observe())
        self.repair("Reader restart",4,"Responding")
        self.assertIn("Recovery/Reader restart",self.observe())
    def test_exhausted(self):
        self.repair("NFL writer",2)
        self.assertFalse(self.observe())
        self.repair("NFL writer",1)
        self.assertIn("Recovery/NFL writer",self.observe())
    def test_one_failed_restart(self):
        self.repair("Monitor start",1)
        self.assertIn("Recovery/Monitor start",self.observe())
    def test_stale_watchdog(self):
        self.put("recovery-3a/watch.json",{"checked":T-361})
        self.assertEqual(self.observe(),{"Watchdog/check unavailable"})
    def test_registry_change(self):
        self.registry([{"id":"311","name":"SECRET"}])
        self.observe()
        self.observe()
        self.registry([{"id":"311"},{"id":"212"}])
        self.observe()
        self.assertEqual(len(self.s["events"]),2)
        self.assertNotIn("SECRET",json.dumps(self.s))
        self.registry([])
        self.assertFalse(self.observe())
        self.s["mode"]="active"
        self.assertFalse(self.dispatch().called)
    def test_mismatched_registry(self):
        self.csv.write_text("changed")
        self.assertEqual(self.observe(),{"NCAA maintenance/check unavailable"})
    def test_shadow_repeated(self):
        self.capture(PUB)
        f,d=self.capture(PUB,suffix="c")
        d["since_previous"]="unchanged"
        self.put(f+"report.json",d)
        self.observe()
        self.observe()
        self.assertEqual(len(self.s["events"]),1)
        self.assertIn("04:05 PM CT",json.dumps(self.s))
        self.assertNotIn("SECRET",json.dumps(self.s))
    def test_timestamp_only(self):
        self.capture(PUB,"timestamp-only")
        self.observe()
        self.assertIn("Timestamp only",json.dumps(self.s))
    def test_missed_publications(self):
        self.capture(PUB)
        self.capture(PUB+600,suffix="c")
        self.observe()
        self.assertEqual(len(self.s["events"]),2)
    def test_corrupt_capture(self):
        f,d=self.capture(PUB)
        self.put(f+"capture.json",{})
        self.assertEqual(self.observe(),{"ELWAY pilot/ELWAY shadow"})
        self.assertNotIn("publication/",json.dumps(self.s))
    def test_publication_mismatch(self):
        f,d=self.capture(PUB)
        d["published"]="2026-12-26T16:02:00-06:00"
        self.put(f+"report.json",d)
        self.assertEqual(self.observe(),{"ELWAY pilot/ELWAY shadow"})
    def test_missing_run(self):
        self.assertIn("ELWAY pilot/ELWAY shadow",self.observe(T+4*3600))
        self.assertFalse(a.shadow(self.r,a.STOP,{}))
    def test_pause_and_missing_keys(self):
        self.incident("COOPER")
        self.observe()
        for mode in ["unpaired","paused","rejected"]:
            self.s["mode"]=mode
            self.assertFalse(self.dispatch().called)
    def test_test_first(self):
        self.start()
        a.schedule_test(self.s,T)
        self.assertFalse(self.dispatch(now=T+119).called)
        self.assertEqual(self.dispatch(now=T+120).call_count,1)
        self.assertEqual(self.s["mode"],"active")
        self.assertEqual(self.dispatch(now=T+180).call_count,1)
    def test_rejected(self):
        e=self.start()
        self.dispatch("rejected")
        self.assertEqual(e["result"],"rejected")
        self.assertFalse(self.dispatch(now=T+600).called)
    def test_backoff(self):
        e=self.start()
        self.dispatch("retry")
        self.assertFalse(self.dispatch(now=T+59).called)
        self.dispatch("retry",T+60)
        self.assertFalse(self.dispatch(now=T+359).called)
        self.dispatch("retry",T+360)
        self.assertEqual(e["result"],"exhausted")
        self.assertFalse(self.dispatch(now=T+1000).called)
    def test_locked(self):
        e=self.start()
        self.dispatch("locked")
        self.assertEqual(e["tries"],0)
        self.assertFalse(self.dispatch(now=T+120).called)
        self.assertTrue(self.dispatch(now=T+300).called)
    def test_uncertain(self):
        e=self.start()
        self.dispatch("unknown")
        self.assertFalse(self.dispatch(now=T+900).called)
        self.assertEqual(e["result"],"unknown")
    def test_crash(self):
        e=self.start()
        def stop(*args):raise RuntimeError()
        with self.assertRaises(RuntimeError):a.deliver(self.s,T,stop,lambda s:None)
        self.assertFalse(self.dispatch(now=T+900).called)
        self.assertEqual(e["result"],"unknown")

from datetime import datetime, timezone
class Cases(unittest.TestCase):
    setUp=Tests.setUp
    put=Tests.put
    health=Tests.health
    capture=Tests.capture
    registry=Tests.registry
    observe=Tests.observe
    dispatch=Tests.dispatch
    incident=Tests.incident
    def prepare(self):
        self.s['mode']='active'
        self.incident('COOPER health')
        self.observe();self.dispatch()
        self.assertIn('Operations/COOPER',self.s['open'])
        self.s['history']=[]
        self.dir='COOPER/attempts/2026-12-26/'
        self.day='2026-12-26'
        self.m=dict(day=self.day,started='2026-12-26T08:00:00-06:00',finished='2026-12-26T08:01:00-06:00',status='needs_review',reason='TimeoutError',diagnostic={'stage':'first_row'},retry=0)
        self.put(self.dir+'result.json',self.m)
        self.h['rows']['COOPER health'][1]='REVIEW'
        self.health()
    def test_new_failure_existing_warning(self):
        self.prepare()
        self.h['rows']['COOPER']=['Attention','needs_review',T]
        self.h['active']['COOPER']=dict(start=T)
        self.health()
        self.observe();self.observe()
        self.assertEqual(self.dispatch().call_count,2)
        self.assertEqual({e[1] for e in self.s['history']},{'COOPER · Collection failed','COOPER · Action needed'})
        self.observe();self.assertEqual(self.dispatch().call_count,0)
    def test_minute(self):
        self.prepare()
        now=a.stamp(self.m['finished'])+10
        a.cooper(self.s,self.r,now)
        self.assertEqual(self.dispatch(now=now).call_count,1)
        self.assertEqual(self.s['history'][0][1],'COOPER · Collection failed')
        for i in [1,2]:
            self.put(self.dir+f'retry{i}/result.json',dict(self.m,retry=i,started=f'2026-12-26T08:{i}2:00-06:00',finished=f'2026-12-26T08:{i}3:00-06:00'))
            a.cooper(self.s,self.r,now+i*750)
            self.assertEqual(self.dispatch(now=now+i*750).call_count,i-1)
    def test_date_roll(self):
        self.prepare()
        for i in [26,27]:
            m=json.loads(json.dumps(self.m).replace('2026-12-26',f'2026-12-{i}'))
            self.put(f"COOPER/attempts/{m['day']}/result.json",m)
            now=a.stamp(m['finished'])+5
            for _ in range(4):a.cooper(self.s,self.r,now)
            self.assertEqual(self.dispatch(now=now).call_count,1)
    def test_redact(self):
        self.prepare()
        self.put(self.dir+'result.json',dict(self.m,reason='SECRET'))
        self.observe()
        self.assertNotIn('SECRET',str(self.dispatch().call_args_list))
    def test_saved_not_imported(self):
        self.prepare()
        self.put(self.dir+'retry1/result.json',dict(self.m,started=self.m['finished'],retry=1,status='saved_locally',session='2026-12-26-0123456789'))
        self.observe()
        self.assertNotIn('recovered',str(self.dispatch().call_args_list))
    def test_advance_once(self):
        self.prepare()
        self.put(self.dir+'result.json',dict(self.m,status='saved_locally',future={'2026-12-27':{'error':'SECRET'}}))
        for _ in range(4):self.observe()
        self.assertEqual(self.dispatch().call_count,1)
        self.assertEqual(self.s['history'][0][1],'COOPER · Future coverage')
    def test_no_games(self):
        self.prepare()
        self.put(self.dir+'result.json',dict(self.m,reason='day_unavailable'))
        self.put('COOPER/health/latest.json',dict(state='NO GAMES',checked=a.datetime.fromtimestamp(T,a.CT).isoformat()))
        self.assertFalse(a.cooper(self.s,self.r,T))
    def test_stale_monitor(self):
        self.prepare()
        self.h['rows']['COOPER health'][1]='Overdue';self.health()
        self.observe();self.observe()
        self.assertIn('Operations/COOPER',self.s['open'])
class Replay(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r=Path(tmp.name)
        def save(name,value):
            p=self.r/'COOPER'/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_text(json.dumps(value))
        day='2026-12-28'
        name=day+'-aaaaaaaaaa'
        stamp=day+'T11:36:00-06:00'
        save('attempts/'+day+'/result.json',dict(day=day,status='needs_review',reason='TimeoutError',
            started=day+'T08:00:00-06:00',finished=day+'T08:01:00-06:00',
            future={d:dict(error='TimeoutError') for d in ['2026-12-29','2026-12-30']}))
        save('health/latest.json',dict(checked=stamp,recovered=dict(day=day,session=name,games=36,received=stamp)))
        save('imports/status.json',dict(checked=stamp,sessions={name:dict(status='ranges_complete',issues=0,games=36)}))
        save('imports/'+name+'/latest.json',dict(session=name,status='ranges_complete',issues=[],missing=[],
             unique_games=36,pages=[{},{}],files=dict(first='a',second='b'),scanned=stamp,
             receipts={k:dict(received=stamp) for k in 'ab'}))
        self.now=a.stamp('2026-12-28T11:39:30-06:00')
        self.s=a.fresh()
        self.s['mode']='active'
        self.h=self.r/'COOPER/health/latest.json'
        self.hit=a.read(self.h)['recovered']
    def test_replay(self):
        for _ in range(4):self.assertTrue(a.cooper(self.s,self.r,self.now))
        self.assertEqual(len(self.s['events']),1)
        event=next(iter(self.s['events'].values()))

        self.assertIn('36 games imported',event['message'])
        self.assertIn('Dec 29, Dec 30',event['message'])
        sender=Mock(return_value='accepted')
        a.deliver(self.s,self.now,sender,lambda s:None)
        self.s=json.loads(json.dumps(self.s))
        self.h.unlink()
        a.cooper(self.s,self.r,self.now+60)
        a.deliver(self.s,self.now+60,sender,lambda s:None)
        sender.assert_called_once()
    def test_auto(self):
        d=self.r/'COOPER/attempts/2026-12-28'
        p=d/'retry1';p.mkdir()
        (p/'result.json').write_text(json.dumps(dict(day='2026-12-28',retry=1,status='saved_locally',session=self.hit['session'],started='2026-12-28T08:15:00-06:00',finished='2026-12-28T08:16:00-06:00')))
        a.cooper(self.s,self.r,self.now)
        self.assertIn('Automatic recovery',str(self.s['events']))
    def test_bad_count(self):
        d=a.read(self.h);d['recovered']['games']=35;self.h.write_text(json.dumps(d))
        with self.assertRaises(ValueError):a.cooper(self.s,self.r,self.now)
        self.assertFalse(self.s['events'])
    def test_ambiguous(self):
        p=self.r/'COOPER/imports/status.json'
        d=a.read(p);d['sessions']['2026-12-28-0123456789']={};p.write_text(json.dumps(d))
        a.cooper(self.s,self.r,self.now)
        self.assertNotIn('recovered',str(self.s['events']))

class Focus(unittest.TestCase):
    setUp=Tests.setUp
    put=Tests.put
    health=Tests.health
    registry=Tests.registry
    capture=Tests.capture
    incident=Tests.incident
    observe=Tests.observe
    dispatch=Tests.dispatch
    def espn(self,age):
        self.s['mode']='active'
        self.incident('ESPN',age)
        self.h['diagnoses']['combined']=dict(urgent=True,keys=['ESPN','NCAA Kalshi'])
        self.h['rows']['ESPN']=['Attention','Review',T-age]
        self.health()
        d=datetime.fromtimestamp(T-age,timezone.utc)
        self.path='NCAA-pilot-202612/archive/'+d.strftime('%Y%m%dT%H%M%SZ-test/')
        self.put(self.path+'start.json',{'started':d.isoformat()})
        self.put(self.path+'schedule-day.json',{'status':200})
    def test_running_then_complete(self):
        self.espn(62)
        self.observe();self.assertFalse(self.dispatch().called)
        self.put(self.path+'report.json',dict(finished=datetime.fromtimestamp(T+17,timezone.utc).isoformat(),issues=[]))
        self.observe(T+30);self.assertFalse(self.dispatch(now=T+30).called)
        self.h['rows']['ESPN']=['Healthy','OK',T-62];self.h['active']={};self.health()
        self.observe(T+60);self.assertFalse(self.dispatch(now=T+60).called)
    def test_overdue(self):
        self.espn(240)
        self.observe();self.assertEqual(self.dispatch().call_count,1)
        self.s=json.loads(json.dumps(self.s));self.observe();self.assertFalse(self.dispatch().called)
    def test_error(self):
        self.espn(62);self.put(self.path+'schedule-day.json',{'error':'timeout'})
        self.observe();self.assertEqual(self.dispatch().call_count,1)
    def test_failure(self):
        self.espn(62);self.put(self.path+'report.json',dict(finished=datetime.fromtimestamp(T-1,timezone.utc).isoformat(),issues=[dict(source='schedule')]))
        self.observe();self.assertEqual(self.dispatch().call_count,1)
    def test_already_migrated(self):
        self.s['cooper_migrated']=True
        Cases.prepare(self)
        self.observe();self.dispatch()
        self.assertFalse(any('Cleared' in x[1] for x in self.s['history']))
        self.assertNotIn('Operations/COOPER',self.s['open'])
        self.s=json.loads(json.dumps(self.s));self.observe();self.assertFalse(self.dispatch().called)
    def test_missing_run_does_not_hide(self):
        self.espn(62)
        self.put(self.path+'start.json',{})
        self.observe();self.assertEqual(self.dispatch().call_count,1)
    def test_stale_vs_absent(self):
        self.assertIn('stale range',a.cooper_reason(dict(reason='TimeoutError',day='x',at_failure=dict(date='x',rows=0,range='1–6'))))
        self.assertEqual(a.cooper_reason(dict(reason='day_unavailable')),'Date unavailable')
class WrongDate(unittest.TestCase):
    setUp=Replay.setUp
    def test_mixed_days(self):
        p=next((self.r/'COOPER/imports').glob('2026-12-28-*/latest.json'))
        doc=a.read(p)
        next(iter(doc['receipts'].values()))['received']='2026-12-27T08:01:00-06:00'
        p.write_text(json.dumps(doc))
        with self.assertRaises(ValueError):a.cooper(self.s,self.r,self.now)
        self.assertFalse(self.s['events'])
