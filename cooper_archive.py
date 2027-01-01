"""Pure COOPER archive parsing and advance receipt checks shared by both readers."""
import hashlib
import plistlib
import re
from decimal import Decimal
from email.parser import BytesParser
from email import policy
from html.parser import HTMLParser

def require(condition, reason):
    if not condition:
        raise ValueError(reason)

class Games(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None
        self.pager = False
        self.span = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "tr":
            self.row = {}
        if tag == "td" and self.row is not None:
            self.cell = a.get("data-col")
            self.row[self.cell] = ""
        if tag == "span" and "ct-page-range" in a.get("class","").split():
            self.pager = True

    def handle_data(self, text):
        if self.cell:
            self.row[self.cell] += text
        if self.pager:
            self.span += text

    def handle_endtag(self, tag):
        if tag == "td":
            self.cell = None
        if tag == "span":
            self.pager = False
        if tag == "tr" and self.row is not None:
            if "away_p_win" in self.row:
                self.rows.append(tuple(" ".join(self.row[k].split()) for k in
                    ("away","away_pts","away_p_win","home","home_pts","home_p_win","line","total")))
            self.row = None

class PairError(ValueError):
    """Only controlled codes and a position leave the parser."""
    def __init__(self, code, position):
        super().__init__(code)
        self.position = position


def advance_pair(probs, position):
    if not all(re.fullmatch(r'[<>]?[0-9]{1,3}(?:\.[0-9]{1,12})?%', p) for p in probs):
        raise PairError("bad_percent", position)
    a, b = [Decimal(p[:-1].lstrip("<>")) for p in probs]
    signs = [p[0] if p[0] in "<>" else "=" for p in probs]
    if max(a,b) > 100:
        raise PairError("probability_range", position)
    if abs(a+b-100) > Decimal("0.1"):
        raise PairError("bound_total" if signs != ["=","="] else "probability_total", position)
    # Consecutive inequalities must admit some p and 100-p in [0,100].
    if signs != ["=","="]:
        lo,hi = Decimal(0),Decimal(100)
        for sign, v in zip(signs,(a,b)):
            if (sign=="<" and v==0) or (sign==">" and v==100):
                raise PairError("incompatible_bounds", position)
        if "=" in signs:
            j = signs.index("=")
            point = 100-(a,b)[j]
            limit = (b,a)[j]
            if not (point < limit if signs[1-j]=="<" else point > limit):
                raise PairError("incompatible_bounds", position)
        else:
            for sign,v in ((signs[0],a), ("<" if signs[1]==">" else ">",100-b)):
                if sign=="<":
                    hi=min(hi,v)
                else:
                    lo=max(lo,v)
            if lo>=hi:
                raise PairError("incompatible_bounds", position)


class Table(Games):
    def __init__(self):
        super().__init__()
        self.teams=[]
        self.neutral=False
        self.meta=[]
        self.structure=[]
        self.in_body=False
        self.body_rows=0
        self.controls=False
        self.selected=[]
        self.which=None
        self.next=[]
        self.btn=None

    def handle_starttag(self,tag,attrs):
        super().handle_starttag(tag,attrs)
        a=dict(attrs)
        classes=(a.get('class') or '').split()
        if tag in ('table','tbody') or 'ct-more' in classes:
            self.structure.append((tag,tuple(classes)))
        if tag=='tbody':
            self.in_body=True
        if tag=='tr' and self.in_body:
            self.body_rows+=1
        if any(k in classes for k in ('ct-page-range','ct-pager')):
            self.controls=True
        if tag=='tr':
            self.teams=[]
            self.neutral=False
        if self.row is not None and self.cell in ('away','home'):
            if 'data-tid' in a:
                self.teams.append((self.cell,a['data-tid'],a.get('title')))
            if a.get('title')=='Neutral site':
                self.neutral=True
        if tag=='select':
            self.which=a.get('aria-label')
        if tag=='option' and 'selected' in a:
            self.selected.append((self.which,a.get('value')))
        if tag=='button':
            self.btn=['disabled' in a,'']

    def handle_data(self,s):
        super().handle_data(s)
        if self.btn is not None:
            self.btn[1]+=s

    def handle_endtag(self,tag):
        if tag in ('tbody','table'):
            self.structure.append(('/'+tag,()))
        if tag=='tbody':
            self.in_body=False
        if tag=='button' and self.btn is not None:
            if self.btn[1].strip() in ('Previous','Next'):
                self.controls=True
            if self.btn[1].strip()=='Next':
                self.next.append(self.btn[0])
            self.btn=None
        if tag=='tr' and self.row and 'away_p_win' in self.row:
            self.meta.append((self.teams,self.neutral))
        super().handle_endtag(tag)

def content(blob,ext):
    if ext=='.webarchive':
        queue=[plistlib.loads(blob)]
        count=0
        while queue:
            count+=1
            require(count<=128,'too_many_frames')
            obj=queue.pop()
            queue.extend(obj.get('WebSubframeArchives',[]))
            yield obj['WebMainResource']['WebResourceData']
    else:
        msg=BytesParser(policy=policy.default).parsebytes(blob)
        for i,part in enumerate(msg.walk()):
            require(i<2048,'too_many_parts')
            if part.get_content_type()=='text/html':
                yield part.get_payload(decode=True)

def read_page(blob,ext,*,advance=False,isolate=False):
    require(not isolate or advance, 'advance_only')
    pages={}
    for b in content(blob,ext):
        if b'data-col="away_p_win"' not in b:
            continue
        h=Table()
        h.feed(b.decode('utf8'))
        require(0<len(h.rows)<=25 and len(h.next)<=1,'bad_table')
        bounds=re.fullmatch(r'(\d+)[–-](\d+)',h.span.strip())
        require(bounds or not h.span and not h.next,'bad_range')
        lo,hi=map(int,bounds.groups()) if bounds else (1,len(h.rows))
        require(1<=lo<=hi<=500 and hi-lo+1==len(h.rows),'count_mismatch')
        games=[]
        for pos,(row,(teams,neutral)) in enumerate(zip(h.rows,h.meta,strict=True),lo):
            require([t[0] for t in teams]==['away','home'] and all(all(t) for t in teams)
                    and teams[0][1]!=teams[1][1]
                    and all(cell or (isolate and k in (2,5)) for k,cell in enumerate(row)),
                    'bad_teams_or_cells')
            probs=[row[2],row[5]]
            if advance:
                try:
                    advance_pair(probs,pos)
                except PairError as exc:
                    if not isolate:
                        raise
                    # Retain the position for pagination and identity checks.
                    # This row has no numeric display or scoring authority.
                    games.append(dict(position=pos, teams=teams, neutral=neutral, cells=row,
                                      precision='withheld', issue=str(exc)))
                    continue
            require(all(re.fullmatch(r'[<>]?\d{1,3}(?:\.\d+)?%',p) for p in probs),'bad_percent')
            vals=[Decimal(p[:-1].lstrip('<>')) for p in probs]
            require(max(vals)<=100 and abs(sum(vals)-100)<=Decimal('0.1'),'bad_probability_pair')
            games.append(dict(position=pos,teams=teams,neutral=neutral,cells=row,
                              precision='bounds' if any(p[0] in '<>' for p in probs)
                              else 'rounded_sum' if sum(vals)!=100 else 'displayed'))
        # A single table can fill the entire 25-row page. Only the complete
        # terminal layout proves it ended here. The row cap is checked above.
        short=bool(not bounds and not h.controls
                   and h.body_rows==len(games)
                   and h.structure==[('table',('ct-t',)),('tbody',()),('/tbody',()),
                                     ('/table',()),('div',('ct-more',))]
                   and re.search(rb'</tbody>\s*</table>\s*</div>\s*<div class="ct-more">\s*</div>\s*</div>\s*<footer class="sb-chart-credit">.*?</footer>',b,re.S))
        data=dict(short=short,start=lo,end=hi,terminal=True if short else (h.next[0] if h.next else None),filters=h.selected,games=games)
        require(lo not in pages or pages[lo]==data,'conflicting_frames')
        pages[lo]=data
    require(len(pages)==1 or ext=='.webarchive' and len(pages)==2 and 1 in pages,'ambiguous_frames')
    result=pages[max(pages)]
    return result,pages.get(1) if len(pages)>1 else None

def rejections(rows):
    return [dict(position=g['position'],page=(g['position']-1)//25+1,
                 row=(g['position']-1)%25+1,reason=g['issue'])
            for g in rows if 'issue' in g]


def extract(folder,m,stage=None,*,isolate=False):
    rows=[]
    seen=set()
    for i,item in enumerate(m['pages'],1):
        if stage:
            stage('archive_readback',i)
        name=f"COOPER-{m['day']}-{i:02}.mhtml"
        path=folder/name
        require(item['file']==name and not path.is_symlink() and path.is_file()
                and 0<path.stat().st_size<=64000000, 'archive_file')
        blob=path.read_bytes()
        require(hashlib.sha256(blob).hexdigest()==item['sha256'],'archive_changed')
        if stage:
            stage('archive_validation',i)
        page,shadow=read_page(blob,'.mhtml',advance=True,isolate=isolate)
        # MHTML can retain HTML defaults instead of current DOM selections.
        # Live filters were checked both before and after saving identical rows.
        live=item['live']
        require(live['day']==m['day'] and live['conference']=='' and
                  live['ids']==[[t[1] for t in g['teams']] for g in page['games']] and
                  list(map(tuple,live['rows']))==[tuple(g['cells']) for g in page['games']],
                  'live_archive_conflict')
        require(not shadow
                  and page['start']==len(rows)+1 and page['terminal'] is (i==len(m['pages']))
                  and len(page['games'])==item['rows'] and item['selected_date']==m['day'],
                  'archive_mismatch')
        terminal=i==len(m['pages'])
        require(0<item['rows']<=25 and (terminal or item['rows']==25)
                and item['terminal'] is terminal and page['end']==len(rows)+item['rows']
                and item['positions'].replace("–","-")==f"{page['start']}-{page['end']}"
                and (not page['short'] or len(m['pages'])==1), 'page_metadata')
        item['archive_defaults']=page['filters']
        for game in page['games']:
            pair=tuple(sorted(t[1] for t in game['teams']))
            require(pair not in seen,'repeated_matchup')
            seen.add(pair)
            rows.append(dict(game,received=item['received'],source=item['sha256']))
    require(rows and len(rows)==m['games'] and not m.get('warning'),'incomplete')
    return rows


# Require the exact snapshot, or a separately reviewed, pinned legacy archive.
# Progress alone and aggregate counts never authorize a displayed number.
def verified_snapshot(folder, parent, day, now, *, reviewed=None):
    import json
    from datetime import date, datetime
    from zoneinfo import ZoneInfo

    observed=parent['day']
    ct=ZoneInfo('America/Chicago')
    def timestamp(value):
        t=datetime.fromisoformat(value)
        require(t.tzinfo is not None and t.astimezone(ct).date().isoformat()==observed,
                'observation_time')
        return t

    entry=parent['future'][day]
    target=folder/'future'/day
    legacy=reviewed is not None
    path=target/('progress.json' if legacy else 'snapshot.json')
    require(not any(p.is_symlink() for p in (folder,folder/'future',target,path))
            and path.is_file() and 0<path.stat().st_size<32000000,'snapshot_path')
    blob=path.read_bytes()
    if legacy:
        # Only reviewed failures after all pages were saved may be replayed.
        receipt=folder/'result.json'
        require(not receipt.is_symlink() and receipt.is_file(),'snapshot_path')
        raw=receipt.read_bytes()
        require(hashlib.sha256(raw).hexdigest()==reviewed['parent']
                and json.loads(raw)==parent and not (target/'snapshot.json').exists()
                and entry['error']=='probability_total'
                and entry['diagnostic']['stage']=='archive_validation'
                and hashlib.sha256(blob).hexdigest()==reviewed['pages'],'snapshot_changed')
    else:
        require('error' not in entry and hashlib.sha256(blob).hexdigest()==entry['sha256'],
                'snapshot_changed')
    snap=json.loads(blob)
    if legacy:
        require(snap['started']==entry['started'] and snap['diagnostic']['stage']=='page_write'
                and snap['diagnostic']['page']==len(snap['pages']),'snapshot_context')
        snap.update(games=reviewed['count'],finished=entry['finished'])
    else:
        require(snap['status'] in ('complete','partial')
                and type(entry['games']) is int and entry['games']==snap['games'],'snapshot_context')
    lead=(date.fromisoformat(day)-date.fromisoformat(observed)).days
    require(parent['authority']==snap['authority']=='diagnostic only'
            and parent['status'] in ('saved_locally','review_unconfirmed','needs_review')
            and day in parent['available_dates'] and not parent.get('window_error')
            and snap['observed_date']==observed and snap['day']==day
            and type(snap['lead_days']) is int and snap['lead_days']==lead>0
            and not snap.get('error')
            and 0<len(snap['pages'])<=20,'snapshot_context')
    when=timestamp(snap['started'])
    require(timestamp(parent['started'])<=when,'start_time')
    for item in snap['pages']:
        received=timestamp(item['received'])
        require(when<=timestamp(item['started'])<=received,'page_order')
        when=received
    require(when<=timestamp(snap['finished'])<=timestamp(parent['finished'])<=now,'finish_time')
    pages=json.dumps(snap['pages'],sort_keys=True)
    games=extract(target,snap,isolate=True)
    issues=rejections(games)
    if legacy:
        require(issues==reviewed['rejected'] and issues,'snapshot_disagreement')
        return when,games
    require(issues==entry.get('rejected',[])==snap.get('rejected',[])
            and (snap['status']=='partial')==bool(issues),'snapshot_disagreement')
    require(json.dumps(snap['pages'],sort_keys=True)==pages and
            json.dumps(games,sort_keys=True)==json.dumps(snap['predictions'],sort_keys=True),
            'snapshot_disagreement')
    return when,games


def advance_reason(entry):
    error=entry.get('error')
    stage=entry.get('diagnostic',{}).get('stage')
    if error=='TimeoutError':
        detail={'select_date':'date selection','select_conference':'conference selection',
                'initial_table':'initial table','first_row':'first row','page_range':'page range','next_page':'next page',
                'frame_lookup':'game frame','table_activation':'table activation',
                'browser_snapshot':'browser snapshot','navigation':'page load',
                'snapshot_setup':'snapshot setup','date_option':'date menu',
                'active_frame':'active frame','table_state':'table state'}.get(stage)
        return 'Capture timed out'+(' · '+detail if detail else '')
    if error in ('bad_probability_pair','probability_total','probability_range','bound_total',
                 'incompatible_bounds','bad_percent'):
        return 'Probability check failed'
    if stage in ('archive_readback','archive_validation','short_archive','snapshot_validation'):
        return 'Archive rejected'
    return 'Capture failed'



# Only internal diagnostics can be surfaced. Raw browser and parser messages
# may contain data from the page, even if they look like short identifiers.
SAFE_REASONS=frozenset("""
active_frame_changed ambiguous_frames archive_changed archive_file archive_mismatch
archive_size bad_percent bad_probability_pair bad_range bad_table bad_teams_or_cells
bound_total changed_during_save check_login_or_game_frame conflicting_frames
count_mismatch date_changed date_menu_review day_changed day_unavailable disabled
empty_cell finish_time inbox_unavailable incompatible_bounds incomplete
invalid_date_menu live_archive_conflict local_change menu_changed
missing_or_conflicting_archive_frame missing_team_ids multiple_visible_games_frames
not_retryable observation_time overlap page_gap_or_size page_limit page_metadata
page_order partial_window probability_range probability_total repeated_matchup
retry_limit snapshot_changed snapshot_context snapshot_disagreement snapshot_path
start_time too_many_frames too_many_parts unchanged_table unexpected_redirect
unknown_mode unstable_terminal wrong_date_filter_or_pager
""".split())


def safe_reason(exc):
    if type(exc) in (ValueError,PairError) and str(exc) in SAFE_REASONS:
        return str(exc)
    return type(exc).__name__
