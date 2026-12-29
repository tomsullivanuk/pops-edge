"""COOPER diagnostic health only. No provider access or capture activation."""
import datetime as dt
import json
import os
import hashlib
from pathlib import Path
from cooper_capture import CT

def assess(root, inbox, now, attempt=None, status=None):
    day=now.date().isoformat()
    if not (root/'enabled').is_file():
        return 'DISABLED','No daily capture expected.'
    attempt=attempt or root/'attempts'/day
    status=status or attempt/'result.json'
    if not status.is_file():
        if now.time()<dt.time(8,30):
            return 'PENDING','Check again at 8:30 AM Central.'
        if attempt.exists():
            return 'INCOMPLETE','Attempt started without a final result. Inspect progress.json.'
        return 'MISSING','No attempt today. Check the capture agent and Mac login.'
    m=json.loads(status.read_text())
    if m['day']!=day:
        return 'REVIEW','Unexpected result date.'
    if m['status']!='saved_locally':
        if m.get('reason')=='inbox_unavailable' and m.get('pages'):
            return 'LOCAL ONLY','Inbox unavailable. Check retained pages. No automatic same-day retry.'
        if m.get('warning'):
            return 'REVIEW','Last page unconfirmed. Check pagination.'
        if m.get('reason')=='day_unavailable':
            from ncaa_day import classify
            return classify(root.parent,m,now) or ('REVIEW','Date unavailable. The schedule could not be verified.')
        return 'FAILED','Check the local result and connection. No automatic same-day retry.'
    session=m['session']
    if not session.startswith(day+'-') or Path(session).name!=session:
        return 'REVIEW','Unexpected session name.'
    dest=inbox/session
    if not (dest/'manifest.json').is_file() or json.loads((dest/'manifest.json').read_text())!=m:
        return 'REVIEW','Missing or different inbox manifest.'
    count=0
    seen=set()
    if not m['pages']:
        return 'REVIEW','No pages.'
    for i,item in enumerate(m['pages'],1):
        name=item['file']
        end=count+item['rows']
        if (name!=f'COOPER-{day}-{i:02}.mhtml' or name in seen or not 1<=item['rows']<=25
            or item['positions'].replace('–','-')!=f'{count+1}-{end}' or item['selected_date']!=day
            or item['terminal'] is not (i==len(m['pages']))):
            return 'REVIEW','Page range or date mismatch.'
        for folder in [attempt,dest]:
            file=folder/name
            if file.is_symlink() or not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest()!=item['sha256']:
                return 'REVIEW','Missing or changed archive.'
        count=end
        seen.add(name)
    if count!=m['games'] or {p.name for p in dest.glob('*.mhtml')}!=seen:
        return 'REVIEW','Unexpected number of games or files.'
    return 'SAVED',f'{count} games in {len(seen)} files verified on Mini. Remote sync unconfirmed.'
