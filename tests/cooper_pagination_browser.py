"""Optional real DOM regression. Inject a fresh, offline Chromium page with a disposable profile."""
from pathlib import Path
from tempfile import TemporaryDirectory

import cooper_capture as capture
from cooper_archive import extract
from tests.test_cooper_archive import table


def markup(start):
    data = table(start, min(144, start+24), start == 126)
    html = data['WebMainResource']['WebResourceData'].decode()
    return (html.replace('<table>', '<table class="ct-t"><tbody>')
            .replace('</table>', '</tbody></table><div class="ct-pager">') + '</div>')


def fixture(page, mode):
    page.set_content('<iframe width="800" height="420"></iframe>')
    frame = page.frames[1]
    frame.set_content('Upcoming games<button aria-pressed="true">Table</button><main></main>')
    frame.evaluate("""([mode, pages]) => {
        const main = document.querySelector('main');
        let index = 0;
        main.innerHTML = pages[index];
        window.clicks = [];
        if (mode === 'replace') {
            main.addEventListener('mousedown', e => e.target.replaceWith(e.target.cloneNode(true)),
                                  {once: true});
        }
        main.addEventListener('click', e => {
            if (e.target.textContent.trim() !== 'Next') return;
            clicks.push(e.isTrusted);
            const update = () => { main.innerHTML = pages[++index]; };
            if (mode === 'ignore') return;
            if (mode === 'delay' && !index) setTimeout(update, 650);
            else update();
        });
    }""", [mode, [markup(i) for i in range(1, 145, 25)]])
    return frame


def stale_second_page(page):
    # Advance-only retries may start with an unsaved default date. Present a
    # fresh first page, then repaint the old rows under the expected range.
    page.set_content('<iframe width="800" height="420"></iframe>')
    frame = page.frames[1]
    day = '2026-12-23'
    source = markup(1).replace('</select>', f'<option value="{day}">Target</option></select>', 1)
    frame.set_content('Upcoming games<button aria-pressed="true">Table</button>' + source)
    frame.evaluate("""fresh => {
        const table = document.querySelector('table');
        const old = table.innerHTML;
        document.querySelector('select').onchange = () => {
            table.innerHTML = new DOMParser().parseFromString(fresh, 'text/html')
                .querySelector('table').innerHTML;
        };
        document.querySelector('.ct-pager button').onclick = e => {
            table.innerHTML = old;
            document.querySelector('.ct-page-range').textContent = '26–50';
            e.target.disabled = true;
        };
    }""", markup(26))
    log = dict(pages=[], observed_date='2026-12-22')
    with TemporaryDirectory() as tmp:
        try:
            capture.capture(page, day, Path(tmp), log, frame, {})
        except ValueError as exc:
            assert str(exc) == 'unchanged_table'
            assert len(log['pages']) == 1 and len(list(Path(tmp).glob('*.mhtml'))) == 1
        else:
            raise AssertionError('accepted an unsaved default page under another date')


def exercise(page):
    """Use one blank, network-denied page. The ignored click takes 30 seconds."""
    assert page.url == 'about:blank'
    stale_second_page(page)
    day = '2026-12-22'
    for mode in ('normal', 'replace', 'delay', 'ignore'):
        frame = fixture(page, mode)
        log = dict(pages=[])
        with TemporaryDirectory() as tmp:
            try:
                log['games'] = capture.capture(page, day, Path(tmp), log, frame)
            except Exception as exc:
                if mode != 'ignore' or capture.safe_reason(exc) != 'TimeoutError':
                    raise
                d = log['diagnostic']
                assert d['stage'] == 'page_range' and len(log['pages']) == 1
                assert d['transitions'][0]['failure']['clicks'] == 1
                assert frame.evaluate('clicks') == [True]
                continue
            assert mode != 'ignore'
            assert [g['position'] for g in extract(Path(tmp), log)] == list(range(1, 145))
            assert frame.evaluate('clicks') == [mode != 'replace', True, True, True, True]
            transitions = log['diagnostic']['transitions']
            assert len(transitions) == 5
            assert sum(t.get('activated', False) for t in transitions) == int(mode == 'replace')
            if mode == 'replace':
                assert transitions[0]['returned']['missed']
            if mode == 'delay':
                assert transitions[0]['returned']['range'] == '1–25'

    # A repaint after Python observes the miss must veto the in-document action.
    frame = fixture(page, 'replace')
    span, _, ids, _ = capture.state(frame, day)
    probe = frame.evaluate_handle(capture._NEXT_PROBE, dict(day=day, span=span, ids=ids))
    try:
        frame.get_by_role('button', name='Next').click()
        assert probe.evaluate('p => p.sample().missed')
        assert not probe.evaluate("""p => {
            document.querySelector('[data-tid]').dataset.tid = 'changed';
            return p.recover();
        }""")
        assert frame.evaluate('clicks') == []
    finally:
        probe.evaluate('p => p.close()')
        probe.dispose()
