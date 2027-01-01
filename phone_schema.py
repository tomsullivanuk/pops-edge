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
