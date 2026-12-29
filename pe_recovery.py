"""Mini-only operational controls. Nothing here writes forecasting or accounting data."""
from contextlib import contextmanager,closing
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from html import escape
import fcntl,json,os,sqlite3,time,socket,ssl,subprocess
from urllib.error import URLError

CT=ZoneInfo("America/Chicago")
LIMITS={'Reader restart':1,'Monitor start':1,'NFL report cache':1,'NFL writer':3,'NCAA writer':3,
        'NFL public read':3,'NCAA market read':3,'ESPN schedule':3,'Notification':2}
ERRORS=(OSError,sqlite3.Error,ValueError,TypeError,KeyError)

def transient(exc):
    if isinstance(exc,URLError):return transient(exc.reason)
    if isinstance(exc,ssl.SSLError) or type(exc).__name__ in ('SSLError','ProxyError','LocalHold'):return False
    return isinstance(exc,(TimeoutError,ConnectionError,socket.gaierror)) or type(exc).__name__ in (
        'ConnectTimeout','ReadTimeout','ConnectionError','ChunkedEncodingError','RemoteDisconnected','IncompleteRead')

def eligible(code,error=None):
    return code in (408,500,502,503,504) or (code is None and transient(error))

class Recovery:
    """One private journal and writer lock per explicit installation."""
    eligible = staticmethod(eligible)
    time = time

    def __init__(self,root,writer):
        self.root,self.writer=root,writer
        self.limits=LIMITS.copy()

    def enabled(self):
        try:return (self.root/'enabled').read_bytes()==b'1'
        except OSError:return False

    def switch(self, payload):
        if not isinstance(payload,dict) or set(payload)!={'enabled'} or type(payload['enabled'])!=bool:
            raise ValueError('Expected recovery setting')
        with (self.root/'control.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            tmp=self.root/'setting.tmp'
            tmp.write_bytes(b'1' if payload['enabled'] else b'0')
            tmp.replace(self.root/'enabled')
        return {'enabled':self.enabled()}

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.root/'events.sqlite',timeout=.5)) as con:
            con.row_factory=sqlite3.Row
            with con:
                con.execute('BEGIN IMMEDIATE')
                con.execute('CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY, at REAL, action TEXT, cause TEXT, result TEXT, done REAL)')
                yield con

    def reserve(self, action,cause):
        if not self.enabled() or action not in self.limits:return
        try:
            with self.db() as con:
                now=time.time()
                if not self.enabled():return
                con.execute("UPDATE log SET result='Unverified',done=? WHERE result='Running' AND at<?",(now,now-600))
                rows=con.execute('SELECT * FROM log WHERE action=? AND at>?',(action,now-3600)).fetchall()
                if any(r['result']=='Running' or r['at']>now for r in rows):return
                if sum(r['result'] in ('Failed','Unverified') for r in rows)>=3:return
                if action in ('Reader restart','Monitor start','NFL report cache') and len(rows)>=self.limits[action]:return
                if action=='Reader restart' and any(r['at']>now-600 for r in rows):return
                con.execute('DELETE FROM log WHERE at<?',(now-86400*31,))
                return con.execute("INSERT INTO log(at,action,cause,result) VALUES(?,?,?,'Running')",(now,action,cause)).lastrowid
        except ERRORS:return

    def finish(self, ticket,result):
        if not ticket:return
        try:
            with self.db() as con:
                con.execute("UPDATE log SET result=?,done=? WHERE id=? AND result='Running'",(result,time.time(),ticket))
        except ERRORS:pass

    def acquire(self, lock,action,deadline=None):
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);return
        except BlockingIOError:pass
        for wait in (1,2,4):
            if deadline and time.time()+wait>=deadline:break
            ticket=self.reserve(action,'Writer busy')
            if not ticket:break
            time.sleep(wait)
            if not self.enabled():
                self.finish(ticket,'Paused');break
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                self.finish(ticket,'Failed')
            else:
                self.finish(ticket,'Lock acquired');return True
        raise BlockingIOError('Writer still busy')

    def warm(self, fetch):
        try:return fetch()
        except Exception as exc:
            ticket=self.reserve('NFL report cache',type(exc).__name__)
            if not ticket:raise
            time.sleep(3)
            if not self.enabled():
                self.finish(ticket,'Paused');raise
            try:
                with self.writer.open('rb') as lock:
                    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    except BlockingIOError:
                        self.finish(ticket,'Writer active');raise
                    fetch()
            except Exception:
                self.finish(ticket,'Failed');raise
            self.finish(ticket,'Validated')

    def notice(self, send,title,msg):
        for attempt in range(3):
            ticket=None
            if attempt:
                ticket=self.reserve('Notification','Dispatch error')
                if not ticket:raise OSError('Notification not delivered')
                time.sleep(attempt)
                if not self.enabled():
                    self.finish(ticket,'Paused');raise OSError('Paused')
            try:send(title,msg)
            except (OSError,subprocess.SubprocessError) as exc:
                self.finish(ticket,'Failed')
                if attempt==2 or isinstance(exc,subprocess.TimeoutExpired) or not self.enabled():raise
            else:
                self.finish(ticket,'Dispatched');return

    def panel(self, token):
        try:
            now=time.time()
            with closing(sqlite3.connect((self.root/'events.sqlite').as_uri()+'?mode=ro',uri=True,timeout=.3)) as con:
                rows=con.execute('SELECT at,action,cause,result,done FROM log WHERE at>=? ORDER BY at DESC',(now-604800,)).fetchall()
            state=self.enabled()
            active='Enabled' if state else 'Paused'
            target='Pause recovery' if state else 'Resume recovery'
            ok=sum(r[3] in ('Responding','Validated','Lock acquired','HTTP 200','Dispatched','Fresh check') for r in rows)
            issues=sum(r[3] in ('Failed','Unverified') or (r[3]=='Running' and now-r[0]>600) for r in rows)
            recent=''.join(f'<li>{datetime.fromtimestamp(at,CT):%b %d %I:%M %p} · {escape(action)} · {escape(cause)} · <b>{escape(result if done or now-at<600 else "Unverified")}</b></li>' for at,action,cause,result,done in rows[:30])
            if not recent:recent='<li>No recovery attempts in the past seven days.</li>'
            watch=(self.root/'watch.json')
            heartbeat=json.loads(watch.read_bytes())['checked'] if watch.exists() else 0
            status='Watchdog current' if 0<=now-heartbeat<=360 else 'Watchdog check pending or overdue'
            return f"""<article id="recovery" style="margin:16px 0;padding:16px">
    <button type="button" id="recovery-switch">{target}</button><strong>Automatic recovery</strong> · {active}
    <div>Last 7 days · {len(rows)} attempts · {ok} successful actions · {issues} failed or unverified</div>
    <p>{status} · Checks every two minutes. Pausing stops new Phase 3A actions. Monitoring, scheduled checks and existing system safeguards continue.</p>
    <details><summary>Recent recovery attempts</summary><ol>{recent}</ol>
    <p>Times are Central. A successful request confirms transport only. Missing observations remain missing.</p></details>
    <span role="status" id="recovery-result"></span></article>
    <script>
    document.getElementById('recovery-switch').onclick=async function(){{
     this.disabled=true;
     try {{
     const res=await fetch('/api/operations/recovery',{{method:'POST',headers:{{'Content-Type':'application/json','X-Pops-Token':'{token}'}},body:JSON.stringify({{enabled:{json.dumps(not state)}}})}});
     if(!res.ok || (await res.json()).enabled!=={json.dumps(not state)}) throw Error();
     location.reload();
     }} catch(e) {{this.disabled=false; document.getElementById('recovery-result').textContent='Could not confirm the change. Refresh and check status.';}}
    }};
    </script>"""
        except ERRORS:return '<p class="warn">Recovery controls unavailable. Check local recovery storage.</p>'
