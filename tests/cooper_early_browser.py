"""Network-denied synthetic Chrome test of pilot-only pre-navigation timing."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cooper_pregame as pilot
from tests.cooper_pagination_browser import markup


def exercise(page):
    from playwright.sync_api import Locator, TimeoutError
    import contextlib

    requests = []
    day = '2027-01-02'
    html = markup(1).replace('2026-12-22', day)
    shell = ('Upcoming games<button aria-pressed="false">Table</button>'
             '<button aria-pressed="true">Capsules</button>' +
             html.split('<table')[0] + '<span class="ct-page-range">1–6</span>')
    intercept = """<script>
        window.observed = [];
        for (const name of ['pointerdown','pointerup','click'])
            window.addEventListener(name, e => {
                observed.push(name);
                if (location.pathname === '/intercept') {
                    e.preventDefault();
                    e.stopImmediatePropagation();
                }
            }, true);
        </script>"""

    def serve(route):
        url = route.request.url
        requests.append(url)
        mode = url.rsplit('/', 1)[1]
        if url.startswith('https://fixture.invalid/'):
            body = f'<iframe src="https://games.test.invalid/{mode}" width="800" height="420"></iframe>'
        else:
            assert url.startswith('https://games.test.invalid/')
            body = intercept + shell
        route.fulfill(content_type='text/html', body=body)

    page.route('**/*', serve)
    with patch.object(pilot, '_EARLY_TABLE', pilot._EARLY_TABLE.replace('.substackcode.com', '.test.invalid')):
        key = pilot.install_table_observer(page)
    assert key
    for mode in ('intercept', 'lost', 'ignored'):
        requests.clear()
        page.goto('https://fixture.invalid/' + mode)
        assert not page.evaluate('k => Object.hasOwn(window,k)', key)
        frame = page.frames[1]
        assert frame.evaluate('k => Object.hasOwn(window,k)', key)
        log = dict(day=day, pages=[])
        action = patch.object(Locator, 'click', return_value=None) if mode == 'lost' else contextlib.nullcontext()
        with TemporaryDirectory() as tmp, action:
            try:
                pilot.collect_today(page, Path(tmp), log, early_key=key)
            except TimeoutError:
                assert log['diagnostic']['stage'] == 'initial_table'
                assert not log['pages'] and log['table_at_failure']['capsules'] is True
            else:
                raise AssertionError('admitted a missing table')
        assert len(requests) == 2
        assert frame.evaluate('observed') == ([] if mode == 'lost' else ['pointerdown','pointerup','click'])
        trace = log['activation']
        assert trace['requested'] and trace['returned']
        keys = ('pointerdown','pointerup','click')
        assert trace['early_events'] == dict.fromkeys(keys, mode != 'lost')
        assert trace['events'] == dict.fromkeys(keys, mode == 'ignored')
        assert frame.evaluate('k => window[k]() === null', key)
        print(mode, trace['early_events'], trace['events'])
