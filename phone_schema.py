"""The entire phone data contract. No arbitrary text crosses this boundary."""
import json
import math
from pathlib import Path

# Fixed public labels and conservative source age limits in minutes.
GROUPS = (
    ("NFL", (("NFL collector", "Collection", 90),
             ("NFL schedule", "Schedule", 1440),
             ("NFL prices", "Market coverage", 90),
             ("NFL results", "Results", 1440))),
    ("NCAA", (("ESPN", "Schedule", 90),
              ("COOPER", "Morning capture", 1440),
              ("COOPER import", "Import", 15),
              ("COOPER health", "Forecast checks", 20),
              ("NCAA Kalshi", "Market coverage", 90))),
)
FIELDS = tuple(item for _, items in GROUPS for item in items)
STATES = ('Healthy', 'Limited', 'Attention', 'Unavailable')


def check(condition):
    if not condition:
        raise ValueError('Unavailable')


def load(path, limit=65536):
    path = Path(path)
    check(path.resolve() == path and path.is_file())
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    check(len(data) <= limit)
    return json.loads(data)


def stamp(value, now):
    check(type(value) in (int, float) and math.isfinite(value)
          and 946684800 <= value <= now)
    return int(value)


def validate(data, now):
    check(set(data) == {'published', 'checked', 'rows', 'version'}
          and data['version'] == 'phone-1')
    published = stamp(data['published'], now)
    checked = stamp(data['checked'], published)
    check(isinstance(data['rows'], list) and len(data['rows']) == len(FIELDS))
    for row in data['rows']:
        check(isinstance(row, list) and len(row) == 2 and row[0] in STATES)
        if row[1] is None:
            check(row[0] == 'Unavailable')
        else:
            stamp(row[1], checked)
    return data


# Separate data file. The origin never imports the reporting code.
SPORTS = ('NFL', 'MLB', 'NCAA')
NFL = frozenset('ARI ATL BAL BUF CAR CHI CIN CLE DAL DEN DET GB HOU IND JAX KC LAC LAR LV MIA MIN NE NO NYG NYJ PHI PIT SEA SF TB TEN WAS'.split())
MLB = dict(zip([*range(108,122),*range(133,148),158],
               'LAA AZ BAL BOS CHC CIN CLE COL DET HOU KC LAD WSH NYM ATH PIT SD SEA SF STL TB TEX TOR MIN PHI ATL CWS MIA NYY MIL'.split(), strict=True))
MAX_BYTES = 1_000_000
COLUMNS = {'away','home','day','minute','kind','model','market','final','model_loss','market_loss'}
KINDS = {'NFL': ('Board','Report'), 'MLB': ('Regular','Postseason'),
         'NCAA': ('Pregame','Unverified','Earlier','Advance','History')}


def code(value):
    import re
    return isinstance(value, str) and re.fullmatch('[A-Z0-9&-]{1,6}', value)


def validate_games(data, now):
    from datetime import date
    check(set(data) == {'version','built',*SPORTS} and data['version'] == 'games-1')
    stamp(data['built'], now)
    for sport in SPORTS:
        part = data[sport]
        if part is None:
            continue
        check(set(part) == {'rows','limited','total','asof','warning'})
        check(part['warning'] is None or (part['limited'] and
              part['warning']=={'NFL':'week2','MLB':'calendar'}.get(sport)))
        check(type(part['limited']) is bool)
        check(type(part['total']) is int and isinstance(part['rows'], list)
              and len(part['rows']) <= min(part['total'], 1200))
        if part['asof'] is not None:
            stamp(part['asof'], data['built'])
        for g in part['rows']:
            check(set(g) == COLUMNS and g['kind'] in KINDS[sport])
            for team in (g['away'], g['home']):
                check(code(team))
                if sport != 'NCAA':
                    check(team in (NFL if sport == 'NFL' else MLB.values()))
            if g['day'] is not None:
                check(date.fromisoformat(g['day']).isoformat() == g['day'])
            m = g['minute']
            check(m is None or (type(m) is int and 0 <= m < 1440 and g['day'] is not None))
            for k in ('model','market','model_loss','market_loss'):
                x = g[k]
                check(x is None or (type(x) in (float,int) and 0 <= x <= 1))
            final = g['final']
            if final is not None:
                check(isinstance(final,list) and len(final)==2 and
                      all(type(x) is int and 0 <= x <= 999 for x in final))
            for k in ('model','market'):
                if g[k+'_loss'] is not None:
                    check(g[k] is not None and final is not None)
            if g['kind'] in ('Board','Advance','Unverified','Pregame','Earlier'):
                check(final is None)
            if g['kind'] in ('Unverified','Earlier'):
                check(g['market'] is None)
    return data
