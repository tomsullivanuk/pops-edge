"""Poll private COOPER visit folders. No browser, network requests or scoring."""
import re, fcntl, hashlib, json, stat
from datetime import datetime
from cooper_capture import record, CT
from cooper_inbox import scan, PARSER

def snapshot(folder):
    entries=[]
    for p in sorted(folder.iterdir()):
        if p.name!='manifest.json' and p.suffix.lower() not in ('.icloud','.webarchive','.mhtml'):
            continue
        s=p.lstat()
        entries.append((p.name,s.st_size,s.st_mtime_ns,s.st_ctime_ns,getattr(s,'st_flags',0),s.st_mode))
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest() if entries else ''

def poll(src,store):
    if src.resolve().is_relative_to(store.resolve()) or store.resolve().is_relative_to(src.resolve()):
        raise ValueError('separate_store_required')
    store.mkdir(mode=0o700,exist_ok=True)
    with (store/'scan.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        items={}
        date=datetime.now(CT).isoformat(timespec='seconds')
        if src.is_symlink() or not src.is_dir():
            record(store/'status.json',dict(checked=date,state='inbox unavailable'))
            raise RuntimeError('inbox unavailable')
        for f in sorted(src.iterdir()):
            if f.suffix.lower() in ('.mhtml','.webarchive'):
                items[f.name]=dict(status='use a dated folder')
                continue
            if not re.fullmatch(r'\d{4}-\d\d-\d\d(-[A-Za-z0-9]+)?',f.name):
                continue
            try:
                if not stat.S_ISDIR(f.lstat().st_mode):raise ValueError()
                if (store/f.name).is_symlink():raise ValueError('unsafe_store')
                sig=snapshot(f)
                cache=store/f.name/'poll.json'
                if not sig and not cache.exists():continue
                if cache.exists() and (store/f.name/'latest.json').exists():
                    previous=json.loads(cache.read_text())
                    if previous.get('parser')==PARSER and previous['signature']==sig:
                        items[f.name]=previous['summary']
                        continue
                result=scan(f,store)
                row=dict(status=result['status'],games=result['unique_games'],issues=len(result['issues']))
                if sig!=snapshot(f):
                    row['status']='changing, retry pending'
                elif 'unverified_live_date' not in result['issues'] and not any(isinstance(i,list) and i[-1] in ('changing_file','cloud_pending','PermissionError','OSError','FileNotFoundError') for i in result['issues']):
                    record(cache,dict(parser=PARSER,signature=sig,summary=row))
                items[f.name]=row
            except Exception as exc:
                items[f.name]=dict(status='check input',error=type(exc).__name__)
        status=dict(checked=date,authority='diagnostic only',sessions=items)
        record(store/'status.json',status)
        return items
