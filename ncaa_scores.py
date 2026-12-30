"""Diagnostic game-day scoring only. Never edits saved observations."""
import hashlib,json,re
from datetime import datetime,timezone,timedelta,date
from zoneinfo import ZoneInfo
from decimal import Decimal,InvalidOperation
from collections import Counter
from ncaa_view import BAD,instant,read,check,key,registry_for,imported,CT

EAST=ZoneInfo('America/New_York')
ERRORS=BAD+(InvalidOperation,)
SIDES=('away','home')

def raw(folder,name):
    meta=read(folder/(name+'.json'))
    path=folder/(name+'.raw')
    check(meta['status']==200 and not path.is_symlink() and path.stat().st_size<64000000)
    blob=path.read_bytes()
    check(hashlib.sha256(blob).hexdigest()==meta['sha256'])
    return json.loads(blob),instant(meta['received'])

def schedule(folder,day,now):
    payload,at=raw(folder,'schedule-'+day)
    start=read(folder/'start.json')
    check(start['version']=='ncaa-pilot-3' and start['authority']=='none'
          and instant(start['started'])<=at<=now and len(payload['events'])<500
          and payload.get('count',len(payload['events']))==len(payload['events']))
    result={}
    for event in payload['events']:
        eid=event['id']
        check(isinstance(eid,str) and eid and eid not in result)
        comp,=event['competitions']
        tip=instant(comp['date'])
        check(tip.astimezone(EAST).date().isoformat()==day)
        by={s['homeAway']:s for s in comp['competitors']}
        check(len(comp['competitors'])==2 and set(by)==set(SIDES))
        teams=[by[s]['team'] for s in SIDES]
        ids=[t['id'] for t in teams]
        check(all(ids) and ids[0]!=ids[1])
        status=comp['status']['type']
        scores=None
        if status['name']=='STATUS_FINAL' and status['state']=='post' and status['completed'] is True and tip<at:
            vals=[by[s].get('score') for s in SIDES]
            if all(isinstance(v,str) and re.fullmatch('[0-9]{1,3}',v) for v in vals):
                a,b=map(int,vals)
                if a!=b and all('winner' not in by[s] or by[s]['winner'] is (vals_i==max(a,b))
                                    for s,vals_i in zip(SIDES,(a,b))):
                    scores=[a,b]
        result[eid]=dict(ids=ids,teams=teams,tip=tip,score=scores,at=at,
                         pre=status['name']=='STATUS_SCHEDULED' and status['state']=='pre' and status['completed'] is False)
    return result

def metric(prob,winner):
    check(0<=prob<=100)
    return dict(p=prob,correct=None if prob==50 else (prob>50)==bool(winner),
                loss=round((prob/100-winner)**2,12))

def quote(folder,report,eid,game,received):
    e,=[e for e in report['games'] if e['id']==eid]
    check(e['schedule']=='schedule-'+game['tip'].astimezone(EAST).date().isoformat()
        and [e[s]['id'] for s in SIDES]==game['ids'] and instant(e['tip'])==game['tip']
        and e['state']=='pre' and e['status']=='STATUS_SCHEDULED')
    if e['book']!='observed':
        return None,{'unmatched':'No matched Kalshi market','failed':'No valid two-sided Kalshi price','inactive':'Inactive Kalshi market',
                     'ambiguous':'Ambiguous Kalshi market'}.get(e['book'],'No verified Kalshi quote')
    ticker=e['candidate_home_yes']
    event=report['markets'][ticker]['event']
    check(re.fullmatch('KXNCAAMBGAME-[0-9]{2}[A-Z]{3}[0-9]{2}[A-Z0-9]+(?:-[A-Z0-9]+)*',event)
          and ticker.startswith(event+'-') and re.fullmatch('[A-Z0-9]+(?:-[A-Z0-9]+)*',ticker[len(event)+1:]) and e['match'] in ('exact','alias')
          and report['markets'][ticker]['status']=='active'
          and sum(x.get('candidate_home_yes')==ticker for x in report['games'])==1)
    data,at=raw(folder,ticker)
    check(game['at']<=at==instant(e['received'])<=instant(report['finished'])<=received<game['tip'])
    check(all(data.get(k,ticker)==ticker for k in ('ticker','market_ticker')))
    best=[]
    for name in ('yes_dollars','no_dollars'):
        levels=data['orderbook_fp'][name]
        prices=[Decimal(p) for p,q in levels if Decimal(q)>0]
        check(len(prices)==len(levels)==len(set(prices)) and all(0<p<1 for p in prices))
        best.append(max(prices))
    bid,ask=best[0],1-best[1]
    check(bid==Decimal(e['bid']) and ask==Decimal(e['ask']) and bid<ask)
    return float((bid+ask)*50),''

def day_rows(pilot,day,rows,received,runs,now):
    # Standalone eligibility needs a saved pregame schedule, not a liquid market.
    candidates=[(at,f) for at,f in runs if received-timedelta(hours=24)<=at<=received
                and (f/('schedule-'+day+'.json')).exists()]
    latest=max(t for t,f in candidates)
    folder,=[f for t,f in candidates if t==latest]
    games=schedule(folder,day,received)
    reg=registry_for(pilot,read(folder/'start.json')['registry_sha256'])
    try:
        check(received-timedelta(minutes=75)<=latest==max(t for t,_ in runs if t<=received))
        report=read(folder/'report.json')
        check(report['version']=='ncaa-pilot-3' and report['authority']=='none' and
              report['registry_sha256']==read(folder/'start.json')['registry_sha256'] and
              latest<=instant(report['finished'])<=received)
    except ERRORS:
        report=None
    outcomes={}
    outcome_note='Awaiting ESPN final'
    for stamp,f in reversed(runs):
        if stamp<latest:break
        if stamp.astimezone(EAST).date()>date.fromisoformat(day)+timedelta(days=1):continue
        if not (f/('schedule-'+day+'.json')).exists():continue
        try:outcomes=schedule(f,day,now)
        except ERRORS:outcome_note='ESPN result file unverified'
        break
    for g in rows:
        matches=[(i,e) for i,e in games.items() if [key(t['location']) for t in e['teams']]==[key(g['a']),key(g['b'])]]
        if len(matches)!=1:
            g['reason']='Unverified COOPER and ESPN matchup'
            continue
        eid,e=matches[0]
        g['id']=eid
        for t in e['teams']:
            entry=reg.get(t['id'])
            if entry and entry['location']==t['location'] and entry['display_name']==t['displayName']:
                league=entry['conference'].removesuffix(' Conference')
                if league and league not in g['leagues']:g['leagues'].append(league)
        final=outcomes.get(eid)
        if final and final['ids']==e['ids'] and final['score']:
            g['score']=final['score']
            g['winner']=int(g['score'][1]>g['score'][0])
        if g.get('withheld'):
            g['reason']=g['withheld']
            continue
        if received>=e['tip'] or not e['pre']:
            g['reason']='Already started at import'
            continue
        if g.get('bounded'):
            g['reason']='COOPER probability given as a bound'
            continue
        if final and (final['ids']!=e['ids'] or final['tip']!=e['tip']):
            g['reason']='ESPN team or tipoff changed'
            continue
        try:
            g['mid'],missing=quote(folder,report,eid,e,received)
        except ERRORS:
            g['mid'],missing=None,'Unverified Kalshi snapshot'
        if 'score' not in g:
            g['reason']=outcome_note if not final or final['pre'] else 'No verified ESPN final'
            continue
        g['c']=metric(g.get('normalized',g['p'])[1],g['winner'])
        if g['mid'] is not None:g['k']=metric(g['mid'],g['winner'])
        g['reason']=missing
    return len(games.keys()-{g['id'] for g in rows})

def history(root,day,now):
    store=root/'COOPER'/'imports'
    pilot=root/'NCAA-pilot-202612'
    season=int(day[:4])-(int(day[5:7])<7)
    first=f'{season}-07-01'
    sessions=read(store/'status.json')['sessions']
    dates={name[:10] for name in sessions}
    dates.update(p.name for p in (root/'COOPER'/'attempts').glob('????-??-??'))
    runs=[]
    for f in (pilot/'archive').glob('20*Z-*'):
        if not f.is_symlink() and re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{32}',f.name):
            stamp=datetime.strptime(f.name[:16],'%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
            if stamp<=now:runs.append((stamp,f))
    runs.sort()
    result=[]
    notes=[]
    for d in sorted(dates,reverse=True):
        if not first<=d<=day:continue
        names=[s for s in sessions if s.startswith(d)]
        if not names:
            try:
                from ncaa_day import classify
                m=read(root/'COOPER'/'attempts'/d/'result.json')
                if (classify(root,m,now) or ('',))[0]=='NO GAMES':continue
            except ERRORS:pass
            notes.append(d+' · No COOPER game-day import')
            continue
        try:
            name,=names
            received,rows,_=imported(store/name,d,sessions[name],now,scoring=True)
        except ERRORS:
            notes.append(d+' · COOPER import incomplete, ambiguous or unverified')
            continue
        try:
            missing=day_rows(pilot,d,rows,received,runs,now)
            if missing:notes.append(f'{d} · {missing} ESPN games without a unique COOPER match')

        except ERRORS:
            for g in rows:
                g.pop('c',None);g.pop('k',None)
                g['reason']='ESPN pregame schedule or local team registry unverified'
        for g in rows:
            g['day']=d
            result.append({k:g[k] for k in ('day','a','b','id','p','pts','leagues','neutral','score','winner','c','k','mid','reason','bounded','withheld','normalized','published') if k in g})
    return summarize(result,notes)

def summarize(result,notes):
    counts=Counter(g['id'] for g in result if g['id'])
    for g in result:
        if counts[g['id']]>1:
            g.pop('c',None);g.pop('k',None)
            g['reason']='Duplicate ESPN event'
    return dict(games=result,notes=notes)
