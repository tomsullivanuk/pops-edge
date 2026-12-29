"""Postseason source isolation. No regular season report or forecast enrollment."""
import json,re,uuid
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
import nfl_schedule as schedule
import nfl_performance_sources as sources
import nfl_comparison_board as board
import retrieve_kalshi_nfl as k

CT=ZoneInfo('America/Chicago')
ROUNDS={
 'WC':(1,6,'Wild Card','wild-card-weekend','2027-01-09','2027-01-16'),
 'DIV':(2,4,'Divisional','divisional-playoffs','2027-01-16','2027-01-23'),
 'CONF':(3,2,'Conference Championships','conference-championships','2027-01-23','2027-01-31'),
 'SB':(4,1,'Super Bowl LXI','super-bowl-sunday','2027-01-31','2027-02-14')}
AFC=set('BAL BUF CIN CLE DEN HOU IND JAX KC LAC LV MIA NE NYJ PIT TEN'.split())
TEAMS={**board.ALIASES,**board.ABBREVIATED_ALIASES}
def require(ok,reason):
    if not ok:raise ValueError(reason)

def query(raw,year,code):
    chunks=[]
    for m in re.finditer(r'self\.__next_f\.push\((\[.*?\])\)</script>',raw.decode()):
        v=json.loads(m[1])
        if len(v)==2 and isinstance(v[1],str):chunks.append(v[1])
    found=[]
    def walk(v):
        if isinstance(v,list):
            for x in v:walk(x)
        elif isinstance(v,dict):
            key=v.get('queryKey')
            if isinstance(key,list) and len(key)==2 and key[0]=='useFetchFootballWeeklyGameDetails':
                a=key[1]
                if str(a.get('season'))==str(year) and a.get('seasonType')=='POST' and str(a.get('week'))==str(ROUNDS[code][0]):
                    require(v['state']['status']=='success','Postseason query failed')
                    found.append(v['state']['data'])
            for x in v.values():walk(x)
    for line in ''.join(chunks).splitlines():
        try:v=json.loads(line.split(':',1)[1])
        except (IndexError,ValueError):continue
        walk(v)
    require(len(found)==1 and isinstance(found[0],list),'Missing or ambiguous postseason query')
    return found[0]

def parse(raw,year,code):
    week,count,label,*_=ROUNDS[code]
    games=query(raw,year,code)
    require(len(games)<=count,'Unexpected playoff population')
    rows=[];ids=set();teams=set()
    for g in games:
        require((g['season'],g['seasonType'],g['week'],g['weekType'])==(year,'POST',week,code),'Round mismatch')
        names=[(g.get(side+'Team') or {}).get('fullName') for side in ('home','away')]
        if any(n in (None,'TBD','To Be Determined') for n in names):continue
        home,away=[schedule.FULL_NAMES[n] for n in names]
        gid=str(uuid.UUID(g['id']))
        require(gid not in ids and home!=away and not teams.intersection([home,away]),'Duplicate playoff game')
        require(((home in AFC)!=(away in AFC))==(code=='SB'),'Conference mismatch')
        teams.update([home,away]);ids.add(gid)
        kickoff=g.get('time')
        if kickoff:
            at=k.aware(kickoff).astimezone(CT)
            require(at.year==year+1 and at.month in (1,2),'Postseason date mismatch')
        result=sources.outcomes_from_games([g],outcome_rule=sources.OVERTIME_OUTCOME_RULE)[g['id']]
        phase=(g.get('summary') or {}).get('phase')
        final=result['state']=='final'
        if final:require(result['home_score']!=result['away_score'],'Tied playoff final')
        rows.append(dict(game_id=gid,season=year,week=label,post=code,home=home,away=away,
            kickoff=kickoff,status=g['status'],phase=phase,final=final,result=result))
    return rows

def collect(tick,due):
    day=tick.at.astimezone(CT).date().isoformat()
    if day<'2027-01-09':return []
    out=[]
    for code,(week,count,label,slug,start,expected) in ROUNDS.items():
        if day<start:continue
        try:
            previous=tick.state['weeks'].get(code)
            checks=tick.state.setdefault('post_checks',{})
            if not previous and code in checks and tick.at-k.aware(checks[code])<timedelta(hours=1):
                tick.issue('NFL.com '+code,'Awaiting confirmed playoff schedule')
                continue
            why=due(previous,tick.at)
            if previous and len(previous['games'])<count and tick.at-k.aware(previous['at'])>=timedelta(hours=1):
                why=why or 'schedule'
            address='https://www.nfl.com/schedules/2026/by-week/'+slug
            if why:
                if not previous:checks[code]=tick.at.isoformat()
                status,raw=tick.request(why,tick.nfl,(address,))
                require(status==200,'Postseason schedule HTTP '+str(status))
                rows=parse(raw,2026,code)
                other_ids={g['game_id'] for name,record in tick.state['weeks'].items()
                           if name!=code for g in record['games']}
                require(all(g['game_id'] not in other_ids for g in rows),'Game ID reused across rounds')
                if previous:
                    key=lambda g:(g['game_id'],g['home'],g['away'])
                    require(set(map(key,previous['games']))<=set(map(key,rows)),'Published playoff matchup changed')
                meta=tick.report['calls'][-1]
                require(all(not g['final'] or (g['kickoff'] and k.aware(g['kickoff'])<k.aware(meta['end'])) for g in rows),'Final before kickoff')
                previous=dict(games=rows,at=meta['end'],source=tick.run.name,
                              digest=meta['sha256'],call=len(tick.report['calls'])-1)
                tick.state['weeks'][code]=previous
            else:
                folder=tick.root/'runs'/previous['source']
                require(folder.parent==tick.root/'runs' and not folder.is_symlink(),'Invalid archive path')
                stem=folder/f"call-{previous['call']:03d}"
                meta=json.loads(stem.with_suffix('.json').read_bytes())
                raw=stem.with_suffix('.body').read_bytes()
                require(meta['request']==[address] and meta['status']==200 and meta['end']==previous['at']
                        and k.digest(raw)==previous['digest']==meta['sha256'] and
                        parse(raw,2026,code)==previous['games'],'Postseason receipt mismatch')
            rows=previous['games']
            tick.report['schedules'][code]=[why or 'reuse',previous['source']]
            if day>=expected and (len(rows)!=count or any(not g['kickoff'] for g in rows)):
                tick.issue('NFL.com '+code,'Incomplete playoff schedule')
            if any(g['result']['state']=='unresolved-outcome' for g in rows):tick.issue('NFL.com '+code,'Unresolved official result')
            out.extend(rows)
        except Exception as exc:tick.issue('NFL.com '+code,exc)
    return out

def route_market(route,params,*,regular,championship):
    if not re.fullmatch(r'/(events/(?:KXSB|KXNFL[AN]FCCHAMP)-27|markets/(?:KXSB|KXNFL[AN]FCCHAMP)-27-[A-Z]{2,3}/orderbook)',route):
        return regular(route,params)
    return championship(route,params)

def title_options(tick,g):
    conference='AFC' if g['home'] in AFC else 'NFC'
    sb=g['post']=='SB'
    series='KXSB' if sb else 'KXNFL'+conference+'CHAMP'
    title='2027 Pro Football Championship' if sb else 'Pro Football '+conference+' Championship'
    event=series+'-27'
    status,raw=tick.request('discovery',tick.kalshi,('/events/'+event,{}),k.aware(g['kickoff']))
    require(status==200,'Championship event unavailable')
    payload=json.loads(raw);e=payload['event']
    require(e['series_ticker']==series and e['event_ticker']==event and e['mutually_exclusive'] is True,'Wrong championship event')
    options={g['home']:[],g['away']:[]}
    for m in payload['markets']:
        name=m.get('yes_sub_title');team=TEAMS.get(name)
        if team not in options or m['status'] not in ('active','open'):continue
        require(m['event_ticker']==event and m['market_type']=='binary' and not m.get('mve_selected_legs') and not m.get('mve_collection_ticker')
                and m['ticker']==event+'-'+('JAC' if team=='JAX' else team)
                and m['rules_primary']==f'If {name} wins the {title}, then the market resolves to Yes.','Championship rule mismatch')
        options[team].append(m)
    require(all(len(v)==1 for v in options.values()) and len({v[0]['ticker'] for v in options.values()})==2,'Missing or ambiguous finalist market')
    return options

def legacy(m,g):
    # Earlier playoff wording uses "at" and sometimes encodes the date only in the event.
    day=k.aware(g['kickoff']).astimezone(board.NY)
    if not m['event_ticker'].startswith('KXNFLGAME-'+day.strftime('%y%b%d').upper()):return None
    name=m.get('yes_sub_title');team=TEAMS.get(name)
    if team not in (g['home'],g['away']) or m.get('market_type')!='binary' or m.get('mve_selected_legs') or m.get('mve_collection_ticker'):return None
    match=re.fullmatch(r'If (.+?) wins the ((.+?) at (.+?) professional football (.+?)), then the market resolves to Yes\.',m['rules_primary'])
    if not match or match[1]!=name or (TEAMS.get(match[3]),TEAMS.get(match[4]))!=(g['away'],g['home']):return None
    allowed=['game originally scheduled for '+day.strftime('%b %d, %Y').replace(' 0',' ')]
    if g['post']=='DIV':allowed.append('divisional round game')
    secondary=f'The following market refers to the team who is the winner (or participant awarded a tie) in the {match[2]}. If this game is postponed or delayed, the market will remain open and close after the rescheduled game has finished (within two weeks). If the cancelled game is not played or is rescheduled further than two weeks out, the market will resolve to a fair price for each team in accordance with the rules. If the game is declared a tie, the market will resolve to 50/50 for both teams.'
    if match[5] in allowed and m.get('rules_secondary')==secondary:return team

def add_markets(tick,g,markets,by_game,key):
    for m in markets:
        try:team=legacy(m,g)
        except (KeyError,ValueError,TypeError):continue
        if team and m not in by_game.get((*key,team),[]):
            by_game.setdefault((*key,team),[]).append(m)
    if g['post'] not in ('SB','CONF') or any(by_game.get((*key,t)) for t in (g['home'],g['away'])):return
    try:
        for team,options in title_options(tick,g).items():
            by_game[(*key,team)]=options
    except Exception as exc:tick.issue('Kalshi discovery',exc)
