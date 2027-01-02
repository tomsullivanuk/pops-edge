"""Offline Chrome only. Supply a blank page with provider networking denied."""
from pathlib import Path
from tempfile import TemporaryDirectory

import cooper_capture as capture
import cooper_window as window
from tests.cooper_pagination_browser import fixture, markup


def exercise(page):
    assert page.url == 'about:blank'
    day = '2026-12-22'
    with TemporaryDirectory() as tmp:
        # Two plausible states with the same old receipt. Ignore the trusted
        # Table event, then mark Table pressed without rendering any rows.
        for switched in (False, True):
            page.set_content('<iframe width="800" height="420"></iframe>')
            frame = page.frames[1]
            frame.set_content('Upcoming games<button aria-pressed="false">Table</button>'
                              '<button aria-pressed="true">Capsules</button>' +
                              markup(1).split('<table')[0] +
                              '<span class="ct-page-range">1–6</span>')
            if switched:
                frame.evaluate("""() => {
                    const [table, capsules] = document.querySelectorAll('button');
                    table.onclick = () => {
                        table.setAttribute('aria-pressed', 'true');
                        capsules.setAttribute('aria-pressed', 'false');
                    };
                }""")
            log = dict(day=day, pages=[])
            try:
                capture.capture(page, day, Path(tmp), log)
            except Exception as exc:
                assert capture.safe_reason(exc) == 'TimeoutError'
                window.failure_state(page, log)
                assert log['diagnostic']['stage'] == 'first_row' and not log['pages']
                assert log['at_failure'] == dict(date=day, rows=0, range='1–6')
                assert log['activation']['events'] == dict(pointerdown=True, pointerup=True, click=True)
                assert log['table_at_failure']['table'] is switched
                assert log['table_at_failure']['capsules'] is not switched
            else:
                raise AssertionError('admitted empty table')

        # Diagnostics cannot block either normal delivery or the existing
        # single guarded replacement-button activation.
        for mode in ('normal', 'replace'):
            frame = fixture(page, mode)
            frame.evaluate("""mode => {
                document.hasFocus = () => {
                    if (mode === 'replace') throw new Error('private');
                    return 'private';
                };
                Object.defineProperty(document, 'hidden', {get: () => 'private'});
            }""", mode)
            log = dict(day=day, pages=[])
            with TemporaryDirectory() as run:
                assert capture.capture(page, day, Path(run), log, frame) == 144
            assert frame.evaluate('clicks') == [mode != 'replace', True, True, True, True]
            traces = log['diagnostic']['transitions']
            assert 'private' not in str(traces)
            assert all(t['settled']['focused'] is None and t['settled']['hidden'] is None
                       for t in traces)

        # Earlier listeners can hide events from a later passive probe.
        # A zero count alone cannot authorize another click.
        frame = fixture(page, 'normal')
        frame.evaluate("""() => {
            window.fourth = 0;
            for (const name of ['pointerdown','pointerup','click'])
                window.addEventListener(name, e => {
                    if (e.target.textContent === 'Next' && clicks.length === 2) {
                        if (name === 'click') fourth++;
                        e.stopImmediatePropagation();
                    }
                }, true);
        }""")
        log = dict(day=day, pages=[])
        try:
            capture.capture(page, day, Path(tmp), log, frame)
        except Exception as exc:
            assert capture.safe_reason(exc) == 'TimeoutError'
            d = log['diagnostic']
            assert d['stage'] == 'page_range' and d['page'] == 4 and len(log['pages']) == 3
            last = d['transitions'][-1]
            assert last['failure']['range'] == '51–75'
            assert not any(last['failure'][k] for k in ('anyDown','anyUp','clicks','missed','recovered'))
            assert frame.evaluate('fourth') == 1
        else:
            raise AssertionError('admitted incomplete slate')
