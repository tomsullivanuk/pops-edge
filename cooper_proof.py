"""Admit stale serialized dates only with local live evidence and a unique schedule."""
from datetime import datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import csv,json,hashlib,re
from urllib.parse import parse_qs, urlsplit
from cooper_archive import read_page
CT=ZoneInfo('America/Chicago')
HISTORIC={'2026-12-28-19435b348e':'1074d7bbb37a9bb8838860c928d4693fbae46088408dc3385b43a2e3ee44689f',
          '2026-12-28-b34e97364e':'291db89d6b158caf6a3d33947171ebac4856bdc983231707fe19e3bc929568cf'}
def check(value,why='invalid COOPER proof'):
    if not value:raise ValueError(why)
def raw(p):
    check(not p.is_symlink() and p.is_file() and p.stat().st_size<=64000000)
    return p.read_bytes()
def read(p):return json.loads(raw(p))
def sha(b):return hashlib.sha256(b).hexdigest()
def at(s):
    x=datetime.fromisoformat(s)
    check(x.tzinfo is not None)
    return x
def key(name):
    if name=='West Virginia Tech':return 'wvu tech'
    return name.removesuffix(' St.').casefold()+(' state' if name.endswith(' St.') else '')

def schedule(root,day,when,games,*,live_proven=False):
    archive=root.parent/'NCAA-pilot-202612/archive'
    runs=[]
    for f in archive.glob('20*Z-*'):
        if re.fullmatch(r'\d{8}T\d{6}Z-[0-9a-f]{32}',f.name):
            stamp=datetime.strptime(f.name[:16],'%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
            if when-timedelta(minutes=75)<=stamp<=when:runs.append((stamp,f))
    stamp=max(t for t,f in runs)
    f,=[p for t,p in runs if t==stamp]
    check(not f.is_symlink())
    start=read(f/'start.json')
    label='schedule-'+day
    meta=read(f/(label+'.json'))
    b=raw(f/(label+'.raw'))
    check(start['version']=='ncaa-pilot-3' and start['authority']=='none' and meta['status']==200
          and stamp<=at(start['started'])<=at(meta['started'])<=at(meta['received'])<=when
          and parse_qs(urlsplit(meta['url']).query,keep_blank_values=True).get('dates')==[day.replace('-','')] and sha(b)==meta['sha256'],'schedule receipt')
    obj=json.loads(b); events=obj['events']
    # ESPN completeness and completeness of the captured table are distinct.
    count=obj.get('count',len(events))
    check(type(count) is int and 0<len(games)<=len(events)==count<500
          and len(events)==len({e['id'] for e in events}),'schedule coverage')
    digest=start['registry_sha256']
    check(re.fullmatch('[0-9a-f]{64}',digest))
    rb=raw(archive/'registries'/(digest+'.csv'))
    check(sha(rb)==digest)
    registry=list(csv.DictReader(rb.decode().splitlines()))
    reg={r['espn_id']:r for r in registry}
    aliases=read(Path(__file__).with_name('cooper_names.json'))
    bytid={a['tid']:a for a in aliases}
    check(len(reg)==len(registry) and len(bytid)==len(aliases)==len({a['id'] for a in aliases}))
    byname={}
    for r in registry:byname.setdefault(key(r['location']),[]).append(r['espn_id'])
    mapping={}
    for e in events:
        comp,=e['competitions']
        check(isinstance(e['id'],str) and e['id'].strip() and at(e['date'])==at(comp['date'])
              and at(comp['date']).astimezone(ZoneInfo('America/New_York')).date().isoformat()==day)
        check(type(comp['neutralSite']) is bool and len(comp['competitors'])==2)
        sides={t['homeAway']:t['team'] for t in comp['competitors']}
        ids=tuple(sides[s]['id'] for s in ['away','home'])
        check(ids not in mapping and ids[::-1] not in mapping and ids[0]!=ids[1])
        for t in sides.values():
            rr=reg[t['id']]
            check(rr['location']==t['location'] and rr['display_name']==t['displayName'] and rr['program_id'],'registry '+t['id'])
        mapping[ids]=e['id'],comp['neutralSite']
    links=[];used=set()
    for g in games:
        ids=[];bound=[]
        for side,tid,title in g['teams']:
            check(tid not in used);used.add(tid)
            a=bytid.get(tid)
            if a:
                r=reg[a['id']]
                check(a['title']==title and r['program_id']==a['program'] and r['location']==a['location'])
                if a['title']=='Columbia College':bound.append(a)
                ids.append(a['id'])
            else:
                check(not any(v['title']==title for v in aliases))
                eid,=byname.get(key(title),[])
                ids.append(eid)
        event,neutral=mapping.pop(tuple(ids))
        check(g['neutral'] is neutral and all(a['date']==day and a['event']==event for a in bound))
        links.append(dict(event=event,ids=ids,locations=[reg[x]['location'] for x in ids]))
    proof=dict(run=f.name,schedule=sha(b),registry=digest,links=links)
    if mapping:
        # Historical exceptions lack independent live selections. Keep their
        # exact-slate rule and preserve the shape of every full-slate proof.
        check(live_proven,'schedule coverage')
        proof['schedule_count']=len(events)
        proof['coverage_gaps']=[
            dict(event=event,ids=list(ids),locations=[reg[x]['location'] for x in ids],
                 neutral=neutral,reason='no_cooper_matchup')
            for ids,(event,neutral) in sorted(mapping.items())]
    return proof

def verify(root,session,manifest,pages,now):
    day=session[:10]
    check(re.fullmatch(r'\d{4}-\d\d-\d\d-[a-f0-9]{10}',session) and manifest['session']==session
          and manifest['day']==day and manifest['authority']=='diagnostic only' and manifest['status']=='saved_locally'
          and not manifest.get('warning') and not root.is_symlink())
    manual=session in HISTORIC
    if manual:
        local=root/'manual'/session
        receipt=raw(local/'result.json')
        check(sha(receipt)==HISTORIC[session] and manifest==read(local/'manifest.json'))
        result=json.loads(receipt)
        check(result['morning_sha256']==sha(raw(root/'attempts'/day/'result.json'))
              and all(result[k]==manifest[k] for k in ('day','session','pages','started','games')))
    else:
        n=manifest['retry']
        check(type(n)==int and 0<=n<=2)
        local=root/'attempts'/day
        if n:local=local/f'retry{n}'
        p=local/'result.json'
        if (local/'delivery-result.json').exists():p=local/'delivery-result.json'
        receipt=raw(p)
        check(json.loads(receipt)==manifest)
    check(not local.is_symlink() and not local.parent.is_symlink())
    t=at(manifest['started']);finished=at(manifest['finished'])
    check(t.astimezone(CT).date().isoformat()==day==finished.astimezone(CT).date().isoformat() and t<=finished<=now)
    games=[];hashes=[];ordered=sorted(pages,key=lambda x:x['start'])
    check(0<len(ordered)==len(manifest['pages'])<=20)
    for i,(m,page) in enumerate(zip(manifest['pages'],ordered,strict=True),1):
        check(m['file']==f'COOPER-{day}-{i:02}.mhtml' and m['selected_date']==day)
        check(t<=at(m['started'])<=at(m['received'])<=finished)
        t=at(m['received'])
        data=raw(local/m['file'])
        check(sha(data)==m['sha256'])
        parsed,shadow=read_page(data,'.mhtml',advance=True,isolate=True)
        check(not shadow and json.loads(json.dumps(parsed))==json.loads(json.dumps(page)),'archive content')
        check(page['start']==len(games)+1 and page['terminal'] is m['terminal'] is (i==len(ordered))
              and 0<m['rows']<=25 and (page['terminal'] or m['rows']==25)
              and m['rows']==len(page['games']) and m['positions'].replace('–','-')==f"{page['start']}-{page['end']}")
        filters=dict(page['filters'])
        check(len(page['filters'])==2 and filters['Conference']=='' and datetime.fromisoformat(filters['Date']).date().isoformat()==filters['Date'])
        if not manual:
            live=m['live']
            check(live['day']==day and live['conference']=='' and live['default_date']==filters['Date']
                  and live['ids']==[[v[1] for v in g['teams']] for g in page['games']]
                  and live["rows"]==[list(g["cells"]) for g in page["games"]])
        # read_page already checked every pair. Even withheld rows must
        # match the raw cells, live selection, identities and schedule.
        games.extend(page['games'])
        hashes.append(m['sha256'])
    check(len(games)==manifest['games'])
    return dict(session=session,source=sha(receipt),hashes=hashes,selected=day,**schedule(root,day,at(manifest['pages'][0]['started']),games,live_proven=not manual))
