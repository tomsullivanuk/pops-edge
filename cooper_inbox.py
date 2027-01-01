"""Diagnostic, network-free, one scan per invocation. Python 3.11+."""
import os, json, re, stat, hashlib
from datetime import date
from cooper_capture import now, record, write
from cooper_archive import require, read_page, rejections

PARSER=2

def digest(b):
    return hashlib.sha256(b).hexdigest()

def stable(path):
    a=path.lstat()
    require(stat.S_ISREG(a.st_mode) and 0<a.st_size<=64000000,'unsafe_file_or_size')
    require(not getattr(a,'st_flags',0)&0x40000000,'cloud_pending')
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW),'rb') as f:
        b=f.read(64000001)
    c=path.lstat()
    require((a.st_ino,a.st_mtime_ns,a.st_size)==(c.st_ino,c.st_mtime_ns,len(b)),'changing_file')
    return b

def scan(folder,store):
    require(not folder.is_symlink() and folder.is_dir(),'inaccessible_session')
    day=date.fromisoformat(folder.name[:10]).isoformat()
    require(re.fullmatch(day+r'(-[a-zA-Z0-9]+)?',folder.name),'session_name')
    require(not store.resolve().is_relative_to(folder.resolve()) and
            not folder.resolve().is_relative_to(store.resolve()),'separate_store_required')
    root=store/folder.name
    require(not root.is_symlink(),'unsafe_store')
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    pages={}
    shadows=[]
    issues=[]
    files={}
    records={}
    indices={}
    for p in sorted(folder.iterdir()):
        ext=p.suffix.lower()
        if ext=='.icloud':
            issues.append('pending_sync')
        if ext not in ('.webarchive','.mhtml'):
            continue
        try:
            blob=stable(p)
            received=now()
            sha=digest(blob)
            files[p.name]=sha
            raw=root/(sha+'.bin')
            require(not raw.is_symlink(),'unsafe_store')
            if not raw.exists():
                with raw.open('xb') as out:
                    out.write(blob)
            require(digest(raw.read_bytes())==sha,'stored_digest_mismatch')
            receipt=root/(sha+'.json')
            require(not receipt.is_symlink(),'unsafe_store')
            if not receipt.exists():
                with receipt.open('xb') as out:
                    out.write(json.dumps(dict(received=received,original=p.name,sha256=sha),indent=2).encode())
            records[sha]=json.loads(receipt.read_text())
            page,shadow=read_page(blob,ext,advance=True,isolate=True)
            if shadow:
                shadows.append(shadow)
            k=page['start']
            indices[p.name]=page
            if k in pages and pages[k]!=page:
                issues.append('conflicting_page_'+str(k))
                continue
            pages[k]=page
        except Exception as exc:
            issues.append([p.name,str(exc) if type(exc)==ValueError and re.fullmatch('[a-z_]+',str(exc)) else type(exc).__name__])
    if any(s!=pages.get(1) for s in shadows):
        issues.append('missing_or_different_page_one')
    if any(x.stem not in records for x in root.glob('*.bin')):
        issues.append('previous_input_removed_or_replaced')
    manifest=folder/'manifest.json'
    if manifest.exists():
        try:
            m=json.loads(stable(manifest))
            legacy=(m.get('status')=='review_unconfirmed' and m.get('warning')=='terminal_unconfirmed'
                    and len(m['pages'])==1 and len(files)==1 and len(indices)==1
                    and next(iter(indices.values()))['short'])
            require(m['day']==day and m['session']==folder.name and
                    (legacy or (m['status']=='saved_locally' and not m.get('warning'))),'manifest_header')
            require(len(m['pages'])==len(files)==len(pages) and
                    {v['file']:v['sha256'] for v in m['pages']}==files,'manifest_files')
            require(sum(len(v['games']) for v in pages.values())==m['games'],'manifest_count')
            for v in m['pages']:
                page=indices[v['file']]
                require(v['selected_date']==day and v['rows']==len(page['games']),'manifest_rows')
                if page['short'] and len(page['games'])==25:
                    # Legacy unconfirmed manifests never proved a full first page.
                    require(not legacy and m.get('pagination')=='single_short_table','manifest_page')
                if legacy:
                    require(v['positions']=='' and v['terminal'] is None,'legacy_marker')
                    continue
                require(
                        v['terminal'] is page['terminal'] and v['positions'].replace('–','-')==
                        str(page['start'])+'-'+str(page['end']),'manifest_page')
        except Exception:
            issues.append('manifest_unverified')
    elif (re.fullmatch(day+'-[0-9a-f]{10}',folder.name)
          or any(p['short'] and len(p['games'])==25 for p in pages.values())):
        issues.append('waiting_for_manifest')
    if any(p['short'] for p in pages.values()) and len(pages)!=1:
        issues.append('mixed_short_and_paged')
    proof=None
    if not issues and pages and any(sorted(p['filters'])!=[('Conference',''),('Date',day)] for p in pages.values()):
        try:
            from cooper_proof import verify,datetime,CT
            proof=verify(store.parent,folder.name,m,list(pages.values()),datetime.now(CT))
        except Exception:
            issues.append('unverified_live_date')
    seen=set()
    missing=[]
    cursor=1
    for start,page in sorted(pages.items()):
        if start>cursor:
            missing.append([cursor,start-1])
        if start<cursor:
            issues.append('range_overlap')
        cursor=page['end']+1
        if page['terminal'] is not (start==max(pages)):
            issues.append('terminal_unconfirmed_or_inconsistent')
        if len(page['filters'])!=2 or set(page['filters'])!={('Conference',''),('Date',day)}:
            if not proof:issues.append('check_date_or_conference_'+str(start))
        for game in page['games']:
            key=tuple(sorted(t[1] for t in game['teams']))
            if key in seen:
                issues.append('repeated_matchup')
            seen.add(key)
    if missing:
        issues.append('missing_ranges')
    result=dict(parser=PARSER,session=folder.name,authority='diagnostic only',scanned=now(),files=files,
                receipts=records,pages=list(pages.values()),unique_games=len(seen),issues=issues,
                missing=missing,status='review' if issues else 'empty' if not pages else 'ranges_complete')
    # Probability-only failures retain their original cells and positions.
    withheld=rejections([g for page in pages.values() for g in page['games']])
    if withheld:
        result['withheld']=withheld
    if proof:
        result.update(date_proof=proof,capture_manifest=m)
    history=root/'history'
    require(not history.is_symlink(),'unsafe_store')
    history.mkdir(exist_ok=True)
    with (history/(result['scanned'].replace(':','-')+'.json')).open('xb') as out:
        out.write(json.dumps(result, indent=2).encode())
    record(root/'latest.json',result)
    return result
