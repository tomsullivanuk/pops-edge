"""Watch only the saved reader and observer. No data collection."""
import time,subprocess,os,fcntl,json
import pe_recovery as r
import edge_health as health

class Watchdog:
    def __init__(self,recovery,home,fetch,kick,notify):
        self.recovery=recovery
        self.home=home
        self.fetch=fetch
        self.kick=kick
        self.notify=notify

    def observed(self):
        try:
            data=json.loads((self.home/'status.json').read_bytes())
            return float(data['checked'])
        except r.ERRORS:return 0

    def responsive(self):
        try:
            raw=self.fetch()
            return bool(raw)
        except (ConnectionError,TimeoutError):return False
        except Exception:return True  # A response or ambiguous failure cannot authorize a restart.

    def fresh(self):
        return health.observe(self.fetch,time.time()).get('Snapshot',[None])[0]=='Healthy'

    def remedy(self, action,cause,operation,verify,result):
        ticket=self.recovery.reserve(action,cause)
        if not ticket:return
        if not self.recovery.enabled():self.recovery.finish(ticket,'Paused');return
        try:
            operation()
            for i in range(15):
                time.sleep(3)
                if verify():
                    self.recovery.finish(ticket,result);return
        except (OSError,subprocess.SubprocessError):pass
        self.recovery.finish(ticket,'Failed')

    def check(self):
        if not self.recovery.enabled():return
        last=self.observed()
        if time.time()-last>660:
            try:
                with (self.home/'monitor.lock').open('rb') as guard:
                    fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    if self.observed()!=last:return
            except OSError:return
            self.remedy('Monitor start','Missing or late check',lambda:self.kick('operations.health'),
                   lambda:self.observed()>last and 0<=time.time()-self.observed()<120,'Fresh check')
        if self.responsive():return
        time.sleep(5)
        if self.responsive():return
        with self.recovery.writer.open('rb') as guard:
            try:fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return
            if self.responsive():return
            self.remedy('Reader restart','Three failed local checks',lambda:self.kick('saved-reader',True),self.fresh,'Responding')

    def alerts(self):
        with self.recovery.db() as con:
            now=time.time()
            con.execute('CREATE TABLE IF NOT EXISTS sent(action TEXT PRIMARY KEY, at REAL)')
            pending=[]
            for action in r.LIMITS:
                data=con.execute('SELECT at,result FROM log WHERE at>? AND action=?',(now-86400,action)).fetchall()
                failures=sum(at>now-3600 and result in ('Failed','Unverified') for at,result in data)
                if failures>=3 or len(data)>=5 or (action in ('Reader restart','Monitor start','NFL report cache') and failures):
                    if not con.execute('SELECT 1 FROM sent WHERE action=? AND at>?',(action,now-86400)).fetchone():
                        pending.append(action)
        if pending:
            self.notify('Recovery review',', '.join(pending)+'. Check Operations for failed or repeated actions.')
            with self.recovery.db() as con:con.executemany('INSERT OR REPLACE INTO sent VALUES(?,?)',[(a,now) for a in pending])

    def main(self):
        with (self.recovery.root/'watch.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.check()
            if self.recovery.enabled():self.alerts()
            tmp=self.recovery.root/'watch.tmp'
            tmp.write_text(json.dumps({'checked':time.time()}))
            tmp.replace(self.recovery.root/'watch.json')
