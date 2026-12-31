"""Full-season presentation over immutable weekly snapshots and workbook rows."""
from copy import deepcopy
import json
import re
from decimal import Decimal
from pathlib import Path
import nfl_comparison_board as board
import nfl_excel_import as excel
import nfl_forecast_import as source
from nfl_board_view import render as weekly_render,esc,display_time,dollars
from nfl_historical_comparisons import attach_history
import nfl_completion as completion


def separate_accounting_notes(result, accounting_issues, settled=()):
    """Keep clean trade-only missing-closure notices out of warning presentation."""
    activity=result.get('activity') or {}
    trade_only={t['ticker'] for t in activity.get('trades', [])}
    blocked={t['ticker'] for t in activity.get('trades', []) if t['needs_review'] or t['settlement_seen']}
    blocked.update(settled)
    blocked.update(d.get('ticker') for d in activity.get('diagnostics', []))
    blocked.update(e['ticker'] for e in activity.get('settlement_events', []))
    notice='No closed position in selected P&L window; open balance unconfirmed'
    blocked.update(d.get('ticker') for d in result['diagnostics'] if d.get('reason')!=notice)
    result['accounting_notes']=[d for d in accounting_issues if d.get('reason')==notice and d.get('ticker') in trade_only-blocked]
    result['diagnostics']=[d for d in result['diagnostics'] if d not in result['accounting_notes']]


def _same_transaction_game(game, official):
    fields = ('season', 'week', 'away', 'home', 'neutral')
    if any(game.get(k) != official[k] for k in fields if k in official):
        return False
    return bool(game.get('kickoff') and official.get('kickoff') and
                board.kalshi.aware(game['kickoff']) == board.kalshi.aware(official['kickoff']))


def _withdraw_kickoff(observed, saved, issues, week):
    """Keep an existing kickoff only when the saved schedule is provably newer."""
    try:
        return board.kalshi.aware(observed) >= board.kalshi.aware(saved)
    except (AttributeError, TypeError, ValueError, OverflowError):
        issues.append(dict(week=week, reason='Cannot verify schedule chronology. Kickoff withheld.'))
        return True


def season_candidate(root, now):
    """Select by receipt before parsing. Older workbooks may use a legacy layout."""
    from performance_reader import safe_path
    records = []
    for path in (root / 'forecasts/sources').glob('*/receipt.json'):
        receipt = json.loads(safe_path(root, path.relative_to(root)).read_bytes())
        records.append((source.timestamp(receipt['imported_at']), path.parent, receipt))
    if not records:
        raise ValueError('Select an ELWAY workbook to display the full season')
    newest = max(item[0] for item in records)
    latest = [item for item in records if item[0] == newest]
    if len(latest) != 1 or newest > source.timestamp(now):
        raise ValueError('Ambiguous or future ELWAY workbook receipt')
    _, folder, receipt = latest[0]
    raw = safe_path(root, folder.relative_to(root) / 'source.xlsx').read_bytes()
    if source.digest(raw) != receipt['source_sha256'] or folder.name != receipt['source_sha256']:
        raise ValueError('Workbook identity mismatch')
    timing = folder / 'file-time.json'
    file_time = None
    if timing.exists() or timing.is_symlink():
        from nfl_forecast_time import validate
        file_time = json.loads(safe_path(root, timing.relative_to(root)).read_bytes())
        validate(file_time, raw, receipt['imported_at'])
    parsed = excel.parse(raw, file_time)
    if source.timestamp(parsed['updated_at']) > newest:
        raise ValueError('Invalid workbook chronology')
    return dict(source=receipt, **parsed)


def _latest_activity(root, snapshots, folders, season, now):
    """Use one verified export. Neither file order nor folder name breaks a tie."""
    from nfl_accounting import latest_activity
    paired = latest_activity(root, now)
    choices = [(source.timestamp(paired[0]), *paired)] if paired else []
    for folder, snap in zip(folders, snapshots):
        activity = snap.get('activity')
        if snap['season'] != season or not activity:
            continue
        stamp = activity['imported_at']
        observed = source.timestamp(stamp)
        if observed > source.timestamp(now):
            continue
        raw = (Path(folder) / 'inputs/activity.csv').read_bytes()
        if source.digest(raw) != activity['source_sha256']:
            raise ValueError('Saved activity changed after replay')
        choices.append((observed, stamp, raw))
    if not choices:
        return None
    newest = max(item[0] for item in choices)
    tied = [(stamp, raw) for at, stamp, raw in choices if at == newest]
    if len({raw for _, raw in tied}) != 1:
        raise ValueError('Conflicting activity imports at the same timestamp')
    return min(tied)


def assemble(data_root,folders,candidate=None,now=None,additional_schedule_root=None):
    now=now or source.now();root=Path(data_root)
    folders = list(folders)
    snapshots=[board.replay(p,check_html=False) for p in folders]
    if candidate is None:
        candidate = season_candidate(root, now)
    season=candidate['season'];saved={}
    for snap in snapshots:
        if snap['season']!=season:continue
        for g in snap['games']:
            key=(g['week'],g['home'],g['away'])
            if key not in saved or snap['generated_at']>saved[key][0]['generated_at']:saved[key]=(snap,g)
    # Use verified observations for both unknown dates and sporting results.
    observations,completion_issues=completion.latest(
        root, season, now, additional_root=additional_schedule_root)
    undated={}
    for receipt in observations.values():
        if receipt.get('error'):continue
        for g in receipt['games']:
            if g['kickoff'] is None:undated[(g['week'],g['home'],g['away'])]=(g,receipt['observed_at'])
    from nfl_activity import transaction_games, parse_transactions
    schedule = transaction_games(observations)
    activity = None
    try:
        recent = _latest_activity(root, snapshots, folders, season, now)
        if recent:
            at, raw = recent
            activity = parse_transactions(raw, at, schedule)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        completion_issues.append(dict(reason='Accounting activity unavailable: '+str(exc)))
    games=[]
    for row in candidate['rows']:
        key=(row['week'],row['home'],row['away']);pair=saved.get(key)
        if pair:
            snap,original=pair;g=deepcopy(original)
            if (snap['forecast_updated_at']==candidate['updated_at'] and 'neutral' in row and 'neutral' in g and g['neutral']==row['neutral']
                and all(o['payout'] and o['displayed_win']==row[role+'_win']
                        for role in ('home','away') for o in g['outcomes'] if o['team']==g[role])):
                g['sheet_forecast']=snap['forecast_updated_at']
            g['source_note']=('File creation time — publication-time proxy ' if snap.get('forecast_time_basis') else 'ELWAY updated ')+display_time(snap['forecast_updated_at'])+' · Prices captured '+display_time(snap['capture_completed_at'])
            if key in undated and _withdraw_kickoff(
                    undated[key][1], snap.get('schedule_received_at'), completion_issues, row['week']):
                g['kickoff']=None
                g['source_note']+=' · Schedule received '+display_time(undated[key][1])+' · Date/time TBD'
            done=False  # Sporting finality comes from validated official summaries below.
            started=bool(g['kickoff'] and board.kalshi.aware(g['kickoff'])<=board.kalshi.aware(now))
            stale=(board.kalshi.aware(now)-board.kalshi.aware(snap['capture_started_at'])).total_seconds()>snap['guards']['quote_seconds']
            g['display_status']='Completed' if done else 'Date/time TBD' if not g['kickoff'] else 'Started' if started else 'Archived prices' if stale else 'Captured prices'
            if stale or started or done or not g['kickoff']:
                for o in g['outcomes']:
                    for r in o['routes']:r['usable']=False
            g['completed']=done
        else:
            g=dict(game_id=f"forecast-{season}-{row['week']}-{row['home']}-{row['away']}",season=season,week=row['week'],home=row['home'],away=row['away'],neutral=row['neutral'],kickoff=None,status='UNKNOWN',venue=None,issues=['Prices not captured; generate the Bet Sheet for a comparison.'],score=None,rank=None,completed=False,display_status='Prices not captured',source_note='Workbook updated '+display_time(candidate['updated_at'])+' · Forecast preview; no weekly comparison captured',outcomes=[dict(team=row[role],displayed_win=row[role+'_win'],payout=None,routes=[],best=None) for role in ('home','away')])
        if not pair and key in undated:
            official,at=undated[key]
            g.update(official)
            g['display_status']='Date/time TBD'
            g['issues']=['Date/time TBD. Awaiting the NFL schedule; no action needed.']
            g['source_note']+=' · Official schedule received '+display_time(at)
        if not pair and candidate.get('file_time'):
            g['source_note']=g['source_note'].replace('Workbook updated ', 'File creation time — publication-time proxy ')
        games.append(g)
    completion.apply(games,observations,now)
    # A saved comparison can reuse an official ID for a different matchup.
    # Compare identities independently of score authority, including disputed finals.
    identities = {g['game_id']: g for g in schedule}
    for game in games:
        official = identities.get(game['game_id'])
        if official and not _same_transaction_game(game, official):
            game['transaction_mismatch'] = True
    history_issues=attach_history(root,games,list(zip(folders,snapshots)),now)
    result=dict(schema='nfl-season-view-v1',season=season,week='All',generated_at=now,games=games,guards=board.GUARDS,scheduled_games=len(games),ranked_games=sum(any(r['usable'] for o in g['outcomes'] for r in o['routes']) for g in games),diagnostics=history_issues+completion_issues,forecast_updated_at=candidate['updated_at'],forecast_verified_at=None,schedule_received_at=None,capture_started_at=now,capture_completed_at=now)
    if candidate.get('file_time'):result['forecast_time_basis']=candidate['file_time']['rule']
    if activity:result['activity']=activity
    from nfl_accounting import load
    coverage = {}
    result['accounting'], accounting_issues = load(root, schedule, now, coverage=coverage)
    result['accounting_enabled'] = (root/'accounting').exists()
    # Keep the original ledger reasons intact while explaining the saved
    # settlement evidence even when it has left the latest activity window.
    settled = coverage.get('settled', set())
    result['diagnostics'].extend(
        dict(issue, evidence='Settlement recorded without a reconciled close')
        if issue.get('ticker') in settled and issue['reason'].startswith('No closed position')
        else issue for issue in accounting_issues)
    # Only clean, matched trade-only records qualify for an informational notice.
    # Missing closures, duplicate activity and other discrepancies stay warnings.
    separate_accounting_notes(result, accounting_issues, settled)
    return result



def contract_result(game, side, yes_team):
    """Sporting alignment of this displayed contract, never realized cash flow."""
    result=game.get('official_result',{})
    if not game.get('completed') or result.get('state')!='final':return ''
    if side not in ('YES','NO') or yes_team not in (game['home'],game['away']):return ''
    home,away=result['home_score'],result['away_score']
    if home==away:
        icon,kind,label='—','tie','Tied final result'
    else:
        winner=game['home'] if home>away else game['away']
        aligned=(yes_team==winner) if side=='YES' else (yes_team!=winner)
        icon,kind,label=('✓','aligned','Matched final result') if aligned else ('×','opposed','Did not match final result')
    note=label+' — game result only; does not indicate sale proceeds, payout or profit.'
    return '<span class="result-mark '+kind+'" role="img" aria-label="'+esc(note)+'" title="'+esc(note)+'">'+icon+'</span>'


def _unattached_transactions(data):
    displayed = {(game['game_id'], outcome['team'])
                 for game in data['games'] if not game.get('transaction_mismatch')
                 for outcome in game['outcomes']}
    def missing(row):
        return (row['game_id'], row['team']) not in displayed

    lots = [row for row in data['accounting'] if missing(row)]
    trades = [row for row in (data.get('activity') or {}).get('trades', []) if missing(row)]
    if not lots and not trades:
        return ''
    parts = [f'<details class="accounting-history"><summary>Other verified transactions · {len(lots)} closed lots · {len(trades)} trade records</summary><h2>Verified transactions without a matching season row</h2>',
             '<p>The verified game is missing from this view or its identity differs from the saved comparison. '
             'Closed lots already count in season accounting. Trade records are shown separately.</p>']
    if lots:
        parts.append('<h3>Reconciled closed lots</h3><ul>')
        for row in lots:
            parts.append(f"<li>{esc(row['ticker'])} · {esc(row['side'].upper())} · "
                         f"Game {esc(row['game_id'])} · Net profit {dollars(row['profit'], True)}</li>")
        parts.append('</ul>')
    if trades:
        parts.append('<h3>Recorded trades</h3><ul>')
        for row in trades:
            parts.append(f"<li>{esc(row['ticker'])} · {esc(row['side'].upper())} · "
                         f"Game {esc(row['game_id'])} · {esc(row['quantity'])} contracts · "
                         f"{esc(row['at'])}</li>")
        parts.append('</ul>')
    return ''.join(parts) + '</details>'


def render(data):
    html=weekly_render(data)
    if data.get('accounting_enabled'):
        lots = data['accounting']
        count = len(lots)
        from nfl_accounting import purchase_key
        purchases = len({purchase_key(row) for row in lots})
        spent = sum((Decimal(row['cost']) + Decimal(row['opening_fee']) for row in lots), Decimal(0))
        proceeds = sum((Decimal(row['proceeds']) for row in lots), Decimal(0))
        profit = sum((Decimal(row['profit']) for row in lots), Decimal(0))
        note = (f'<aside class="accounting-summary" aria-label="Season reconciliation">'
                f'<b>Season reconciliation</b> · {count} reconciled closed lots across {purchases} purchases · '
                f'Closed cost {dollars(spent)} · Gross proceeds {dollars(proceeds)} · '
                f'Realized profit {dollars(profit, True)}'
                '<small>All reconciled season lots, counted once; independent of table filters. '
                'Gross proceeds include returned stake. Profit deducts purchase cost and both fees. '
                'Current holdings remain unverified.</small></aside>')
        html = html.replace('<div class="scroll">', note+'<div class="scroll">', 1)
        html = html.replace('<div class="guide">', _unattached_transactions(data)+'<div class="guide">', 1)
    html=html.replace('</style>', '.accounting-summary{font-size:13px;padding:12px 14px;background:#f4f7fa;border:1px solid #dce4ec;border-radius:8px;margin:12px 0}.accounting-summary small{display:block;margin-top:4px;white-space:normal}.accounting-history{margin:16px 0;font-size:13px}.accounting-history summary{cursor:pointer;color:#0b2341;font-weight:600}.accounting-history li{overflow-wrap:anywhere}</style>',1)
    html=html.replace('</style>', '.archived-price{color:#93551f;font-weight:600}.archived-gap{background:#fff7e8}.comparison-note{font-size:12px;color:#64748b;margin:0 0 14px}</style>',1)
    html=html.replace('</style>', 'tbody[data-completed="true"] .contract{background:#e5e7eb;color:#4b5563;border-color:#d1d5db}</style>',1)
    html=html.replace('</style>', '.result-mark{display:inline-flex;align-items:center;justify-content:center;margin-left:7px;width:20px;height:20px;border-radius:50%;font-size:16px;font-weight:700;vertical-align:middle}.result-mark.aligned{color:#26704c;background:#edf5f0}.result-mark.opposed{color:#a34b48;background:#fbefee}.result-mark.tie{color:#64748b;background:#eef0f3}.result-legend{font-size:12px;color:#64748b;margin:0 0 14px}.result-legend .result-mark{margin:0 3px 0 12px}.result-legend .result-mark:first-child{margin-left:0}.contract-result{display:inline-flex;flex-flow:row nowrap;align-items:center;gap:8px;white-space:nowrap}.contract-result .contract{display:inline-block;flex:none}.contract-result .result-mark{display:inline-flex;flex:none;margin:0}.betsheet th:nth-child(4),.betsheet td:nth-child(4){width:150px;min-width:150px;white-space:nowrap}.betsheet th:nth-child(6),.betsheet td:nth-child(6){width:180px;min-width:180px}.betsheet th:nth-child(5),.betsheet td:nth-child(5){width:112px;min-width:112px}.betsheet th:nth-child(7),.betsheet td:nth-child(7){width:140px;min-width:140px}.betsheet th:nth-child(9),.betsheet td:nth-child(9){width:100px;min-width:100px}.betsheet th:nth-child(10),.betsheet td:nth-child(10){width:72px}'+'</style>',1)
    html=html.replace('<div class="scroll">', '<p class="result-legend"><span class="result-mark aligned">✓</span> Matched final result <span class="result-mark opposed">×</span> Did not match <span class="result-mark tie">—</span> Tie · Game result only; separate from your payout or profit.</p>'+'<div class="scroll">',1)
    for g in data['games']:
        for o in g['outcomes']:
            ident=esc(g['game_id']+'-'+o['team'])
            html=html.replace('<tbody data-id="'+ident+'"','<tbody data-week="'+str(g['week'])+'" data-game="'+esc(g['game_id'])+'" data-completed="'+str(g['completed']).lower()+'" data-id="'+ident+'"')
        match=esc(g['away']+' at '+g['home'])
        # Match can repeat in later weeks: target each tbody rather than global text.
        for o in g['outcomes']:
            ident=esc(g['game_id']+'-'+o['team']);start=html.index('data-id="'+ident+'"');end=html.index('</tbody>',start)
            section=html[start:end]
            status=g['display_status'] if g['display_status']!='Captured prices' else 'Scheduled'
            result=g.get('official_result',{})
            if result.get('state')=='final':
                status=('Final (OT)' if result['overtime'] else 'Final')+': '+g['away']+' '+str(result['away_score'])+'–'+g['home']+' '+str(result['home_score'])
            subtitle=('Neutral · ' if g['neutral'] else '')+status
            main,rest=section.split('</tr>',1)
            cells=list(re.finditer(r'<td\b[^>]*>.*?</td>',main,re.S))
            cell=cells[1]
            main=main[:cell.start()]+'<td class="match" data-sort="'+match+'">'+match+'<small>'+esc(subtitle)+'</small></td>'+main[cell.end():]
            cell=cells[0]
            date_cell=cell.group().replace('<small>',' · Week '+str(g['week'])+'<small>',1)
            main=main[:cell.start()]+date_cell+main[cell.end():]
            section=main+'</tr>'+rest
            note='<p>'+esc(g['source_note'])+'</p>'
            if result:
                note+='<p><b>Official NFL result</b> · '+esc(status)
                if result.get('observed_at'):note+=' · Observed '+esc(display_time(result['observed_at']))
                if result.get('url'):note+=' · '+esc(result['url'])
                note+='</p><p>'+esc('; '.join(result.get('issues',[])))+'</p><p>Saved source: '+esc(result.get('source',''))+'</p>'
            section=section.replace('<p>ELWAY win:', note+'<p>ELWAY win:')
            displayed_gap=re.search(r'data-gap="([^"]*)"', section)[1]
            historical=o.get('historical')
            if historical:
                route=historical['route'];value=historical['outcome']['payout']
                gap=Decimal(value['central'])-Decimal(route['cost']['total'])
                main,rest=section.split('</tr>',1)
                cells=list(re.finditer(r'<td\b[^>]*>.*?</td>',main,re.S))
                # Filter the displayed saved economics independently of current
                # eligibility. data-gap remains empty for archived comparisons.
                displayed_gap=str(gap)
                replacements=[
                    '<td><span class="contract">'+esc(route['side'].upper()+' '+route['yes_team'])+'</span></td>',
                    '<td class="num" data-sort="'+esc(value['central'])+'">'+dollars(value['central'])+'</td>',
                    '<td class="num" data-sort="'+esc(route['cost']['price'])+'">'+dollars(route['cost']['price'])+'<small class="archived-price">Archived price</small><small>'+esc(display_time(route['book_received_at']))+'</small></td>',
                    '<td class="num gap archived-gap" data-sort="'+esc(gap)+'">'+dollars(gap,True)+'</td>']
                for index in range(6,2,-1):
                    cell=cells[index];main=main[:cell.start()]+replacements[index-3]+main[cell.end():]
                detail=('<p><b>Historical comparison</b> · quote captured '+esc(display_time(route['book_received_at']))+
                        (' · File creation time — publication-time proxy ' if historical.get('forecast_time_basis') else ' · ELWAY updated ')+esc(display_time(historical['forecast_updated_at']))+
                        ' · verified '+esc(display_time(historical['forecast_verified_at']))+'.</p><p>'+esc(route['ticker'])+
                        ' · '+esc(route['side'].upper())+' · original ELWAY win '+esc(historical['outcome']['displayed_win'])+
                        ' · original contract value '+dollars(value['central'])+' · estimated fee '+dollars(route['cost']['estimated_fee'])+
                        ' · total one-contract cost '+dollars(route['cost']['total'])+'. '+esc(historical['fee_model'])+
                        '. These archived values can be filtered by their saved difference, but remain excluded from current comparisons.</p><p>Saved source: '+esc(historical['source_bundle'])+'</p>')
                rest=rest.replace('<td colspan="10">','<td colspan="10">'+detail,1)
                rest=rest.replace('<p>ELWAY win:', '<p>Latest snapshot ELWAY win:')
                rest=rest.replace('<p>ELWAY payout range:', '<p>Latest snapshot ELWAY payout range:')
                section=main+'</tr>'+rest
            elif not any(r['usable'] for r in o['routes']):
                section=section.replace('<td>—</td>','<td>—<small>No saved pregame comparison</small></td>',1)
            section=section.replace('data-gap="', 'data-displayed-gap="'+esc(displayed_gap)+'" data-archived="'+str(bool(historical)).lower()+'" data-gap="',1)
            main,rest=section.split('</tr>',1)
            badge=re.search(r'<span class="contract">(YES|NO) ([A-Z]+)</span>',main)
            if badge:
                marker=contract_result(g,badge[1],badge[2])
                if marker:
                    # Keep manual Contract sorting based on the label, not the icon.
                    main=main.replace('<td>'+badge[0],'<td data-sort="'+esc(badge[1]+' '+badge[2])+'">'+badge[0],1)
                    main=main.replace(badge[0],'<span class="contract-result">'+marker+badge[0]+'</span>',1)
            section=main+'</tr>'+rest
            html=html[:start]+section+html[end:]
    weeks=sorted({g['week'] for g in data['games']});teams=sorted({g[k] for g in data['games'] for k in ('home','away')})
    controls='<label>Week <select id="seasonWeek"><option value="">All weeks</option>'+''.join(f'<option>{w}</option>' for w in weeks)+'</select></label><label>Team <select id="seasonTeam"><option value="">All teams</option>'+''.join('<option>'+t+'</option>' for t in teams)+'</select></label>'
    html=html.replace('<div class="toolbar">','<div class="toolbar">'+controls)
    # The tab already identifies this view; begin with filters, then their summary.
    a=html.index('<h1>');b=html.index('<div class="toolbar">',a)
    html=html[:a]+html[b:]
    html=html.replace('<input id="search" type="search" aria-label="Filter team abbreviation" placeholder="Find a team or match">','')
    html=html.replace('<span id="count"></span></div>','</div><p id="count" role="status" aria-live="polite"></p>')
    html=html.replace("const term=document.getElementById('search').value.trim().toUpperCase();", "const term='';")
    html=html.replace("document.getElementById('search').addEventListener('input',filter);", '')
    html=html.replace('<label><input id="positive" type="checkbox"> Positive differences only</label>', '<label>Difference after fee <select id="positive"><option value="">All</option><option value="0">Greater than $0.00</option><option value="0.05">Greater than $0.05</option><option value="0.075">Greater than $0.075</option><option value="0.10">Greater than $0.10</option></select></label><label><input id="omitCompleted" type="checkbox"> Omit completed games</label>')
    html=html.replace("document.getElementById('positive').checked&&!(g.dataset.gap!==''&&Number(g.dataset.gap)>0)", "document.getElementById('positive').value!==''&&!(g.dataset.displayedGap!==''&&Number(g.dataset.displayedGap)>Number(document.getElementById('positive').value))")
    a=html.index('function age(){');b=html.index('</script>',a)
    html=html[:a]+html[b:]
    html=html.replace("let n=0;groups.forEach", "const week=document.getElementById('seasonWeek').value,team=document.getElementById('seasonTeam').value,omitCompleted=document.getElementById('omitCompleted').checked;let n=0;groups.forEach")
    html=html.replace("g.hidden=!g.dataset.search.includes(term)","g.hidden=(week!==''&&g.dataset.week!==week)||(team!==''&&!g.dataset.search.split(' ').includes(team))||(omitCompleted&&g.dataset.completed==='true')||!g.dataset.search.includes(term)")
    html=html.replace("document.getElementById('count').textContent=n+' outcomes shown';", "const visible=groups.filter(g=>!g.hidden),gaps=visible.filter(g=>g.dataset.gap!=='').map(g=>Number(g.dataset.gap)),archived=visible.filter(g=>g.dataset.archived==='true');document.getElementById('count').textContent=new Set(visible.map(g=>g.dataset.game)).size+' games · '+n+' outcomes shown · '+gaps.length+' current comparable outcomes · '+archived.length+' archived comparisons';")
    extra="document.querySelectorAll('#seasonWeek,#seasonTeam,#omitCompleted').forEach(e=>e.addEventListener('change',filter));"
    html=html.replace('</script>',extra+'</script>')
    html=html.replace('<div class="scroll">', '<p class="comparison-note">Difference filters use the displayed saved values. Archived prices are historical, not current quotes. Filtering does not refresh prices.</p><div class="scroll">',1)
    # A composite view has no single source capture or verification time.
    a=html.index('<p>File creation time — publication-time proxy' if data.get('forecast_time_basis') else '<p>ELWAY updated:');b=html.index('</p>',a)+4
    html=html[:a]+'<p>Full-season view assembled: '+esc(display_time(data['generated_at']))+'. Individual game source times appear in Details. Price captures vary by week; archived prices remain historical when filtered by saved difference. Filtering does not refresh prices. Workbook-only games show probabilities as an unverified preview; no contract value or difference is inferred.</p>'+html[b:]
    if data.get('forecast_time_basis'):
        html=html[:a]+'<p>File creation time — publication-time proxy. Publisher update time and model age are unknown.</p>'+html[a:]
    html=html.replace('<p><a href="comparison.json">Saved comparison data</a> · <a href="complete.json">Manifest</a></p>','')
    html=html.replace('Missing or excluded quotes stay at the bottom and have no numeric difference.', 'Historical comparisons retain their original values and dated quote. Difference filters include their displayed saved values; current-comparison eligibility is unchanged. Missing comparisons stay unavailable.')
    if data['diagnostics']:
        html=html.replace('<div class="scroll">','<p class="reason">Some saved history or official results could not be verified. See calculation notes for details.</p><div class="scroll">',1)
    if data.get('accounting_enabled'):
        html=html.replace('Some saved history or official results could not be verified.', 'Some saved history, accounting or official results could not be verified.')
    html=html.replace('</style>', '.betsheet th button{white-space:normal}.betsheet th:nth-child(4),.betsheet td:nth-child(4){width:112px;min-width:112px}.betsheet th:nth-child(5),.betsheet td:nth-child(5){width:90px;min-width:90px}.betsheet th:nth-child(6),.betsheet td:nth-child(6){width:140px;min-width:140px}.betsheet th:nth-child(7),.betsheet td:nth-child(7){width:120px;min-width:120px}.betsheet .wager{min-width:150px;max-width:190px;white-space:normal}.betsheet .wager small{white-space:normal}</style>',1)
    return html
