"""Interpret only the absent-date result. Never change original capture records."""
import json
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

def classify(root, attempt, now):
    if (attempt.get('status')!='needs_review' or attempt.get('reason')!='day_unavailable'
        or attempt.get('pages')!=[] or attempt.get('warning')):
        return None
    try:
        day=attempt['day']
        at=datetime.fromisoformat(attempt['finished'])
        if at.tzinfo is None or at>now or at.astimezone(ZoneInfo('America/Chicago')).date().isoformat()!=day:
            return None
        archive=root/'NCAA-pilot-202612/archive'
        # Nearest completed schedule observation at or just before the morning attempt.
        runs=[]
        utc=at.astimezone(timezone.utc)
        for hour in (utc,utc-timedelta(hours=1),utc-timedelta(hours=2)):
            for path in archive.glob(hour.strftime('%Y%m%dT%H')+'*'):
                if re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{32}',path.name):
                    stamp=datetime.strptime(path.name[:16],'%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
                    if stamp<=utc and utc-stamp<=timedelta(minutes=75):
                        runs.append((stamp,path))
        stamp=max(t for t,_ in runs)
        folder,=[p for t,p in runs if t==stamp]
        path=folder/'report.json'
        if folder.is_symlink() or path.is_symlink() or path.stat().st_size>32000000:
            return None
        report=json.loads(path.read_bytes())
        end=datetime.fromisoformat(report['finished'])
        count=report['days'][day]
        if (not stamp<=end<=at or report['version']!='ncaa-pilot-3' or report['authority']!='none'
            or type(count)!=int or not 0<=count<500 or not isinstance(report['games'],list)
            or not isinstance(report['issues'],list)):
            return None
        label='schedule-'+day
        if any(x['source'].startswith(label) or x['source'] in (day,'schedule') for x in report['issues']):
            return None
        events=[x for x in report['games'] if x['schedule']==label]
        if len(events)!=count or len({x['id'] for x in events})!=count:
            return None
        if count==0:
            return 'NO GAMES','No games on the ESPN schedule at capture time.'
        return 'PREDICTIONS PENDING',f'ESPN game count at capture was {count}. The date was unavailable in COOPER at capture time.'
    except (OSError,KeyError,AttributeError,ValueError,TypeError,OverflowError):
        return None
