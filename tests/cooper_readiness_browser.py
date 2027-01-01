"""Opt-in offline DOM regression. Inject a disposable network-denied Chromium page."""
import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cooper_capture as c
import cooper_window as window
from tests.cooper_pagination_browser import markup
from tests.test_cooper_archive import table


def exercise(page, mode="cold"):
    today = dt.datetime.now(c.CT).date()
    day = (today + dt.timedelta(days=1)).isoformat()
    initial = today.isoformat()
    page.set_content('<iframe width="800" height="420"></iframe>')
    frame = page.frames[1]
    prefix = 'Upcoming games<button aria-pressed="true">Table</button>'
    default = table(1, 13, True)['WebMainResource']['WebResourceData'].decode()
    default = default[default.index('<table>'):default.index('<span class="ct-page-range">')]
    default = default.replace('<table>', '<table class="ct-t">') + '<div class="ct-more"></div>'
    source = markup(26).replace('2026-12-22', initial).replace('26–50', '1–25')
    source = source.replace('</select>', f'<option value="{day}">{day}</option></select>', 1)
    target = source[source.index('<table'):].replace('<button>', '<button disabled>')
    controls = source[:source.index('<table')]
    placeholder = '<div class="ct-pager"><span class="ct-page-range">1–6</span><button>Next</button></div>'
    frame.set_content(prefix + controls + '<main>' + placeholder + '</main>')
    frame.evaluate("""([mode, prior, target]) => {
        const main=document.querySelector('main'), date=document.querySelector('select');
        window.actions=[];
        date.onchange=()=>{
            const ready=!!main.querySelector('table');
            actions.push(ready);
            // Hypothesis under test: activating before hydration strands the pager.
            if (mode==='empty') {
                main.innerHTML='<div>No games scheduled</div>';
                return;
            }
            if (!ready) {
                main.innerHTML='<span class="ct-page-range">1–6</span>';
                return;
            }
            if (mode==='stale') return;
            main.innerHTML=target;
            if (mode==='partial_target') main.querySelector('tr').remove();
            if (mode==='duplicate') {
                const rows=main.querySelectorAll('tr');
                const ids=rows[0].querySelectorAll('[data-tid]');
                rows[1].querySelectorAll('[data-tid]').forEach((x,i)=>x.dataset.tid=ids[1-i].dataset.tid);
            }
        };
        const original=date.value;
        if (mode==='never') return;
        setTimeout(()=>{
            if (date.value!==original) return;
            main.innerHTML=prior;
            if(mode==='wrong_frame') window.frameElement.hidden=true;
            if(mode==='replace') date.replaceWith(date.cloneNode(true));
            if(mode==='partial') main.querySelector('[data-tid]').remove();
            if(mode==='wrong_date') date.value=date.options[1].value;
        }, mode==='cold' ? 3276 : 350);
    }""", [mode, default, target])
    log = dict(day=initial, pages=[])
    with TemporaryDirectory() as tmp, patch.object(c, 'open_table', return_value=frame):
        # Use the real locator and stale-ID waits with shorter failure deadlines.
        wait = frame.wait_for_function
        def bounded(js, **kwargs):
            if mode in ('never', 'partial', 'stale'):
                kwargs['timeout'] = min(1400, kwargs['timeout'])
            return wait(js, **kwargs)
        with patch.object(frame, 'wait_for_function', side_effect=bounded):
            window.collect(page, initial, Path(tmp), log, only={day})
        entry = log['future'][day]
        actions = frame.evaluate('actions')
        print(mode, actions, entry.get('games'), entry.get('error'), entry['diagnostic']['stage'])
        if mode=='cold':
            assert actions==[True] and entry.get('games')==25, entry
            assert (Path(tmp)/'future'/day/'snapshot.json').exists()
        else:
            expected = {
                'empty':'first_row', 'stale':'first_row', 'duplicate':'table_state',
                'partial_target':'table_state', 'never':'initial_table', 'partial':'initial_table',
                'wrong_date':'initial_table', 'replace':'initial_table', 'wrong_frame':'initial_table',
            }
            assert entry['diagnostic']['stage']==expected[mode], entry
            assert 'error' in entry and not list(Path(tmp).rglob('snapshot.json'))
            assert actions==([] if mode in ('never','partial','wrong_date','replace','wrong_frame') else [True])


def stale_later_target(page):
    """Mix one opening matchup into a later target after a clean first target."""
    today = dt.datetime.now(c.CT).date()
    initial, first, second = [(today + dt.timedelta(days=i)).isoformat() for i in range(3)]
    page.set_content('<iframe width="800" height="420"></iframe>')
    frame = page.frames[1]
    source = markup(1).replace('2026-12-22', initial)
    options = ''.join(f'<option value="{d}">{d}</option>' for d in (first, second))
    source = source.replace('</select>', options + '</select>', 1)
    frame.set_content('Upcoming games<button aria-pressed="true">Table</button>' + source)
    frame.evaluate("""pages => {
        const table = document.querySelector('table');
        const stale = table.querySelector('tr').cloneNode(true);
        document.querySelector('select').onchange = () => {
            table.innerHTML = new DOMParser().parseFromString(pages.shift(), 'text/html')
                .querySelector('table').innerHTML;
            if (!pages.length) table.querySelector('tr').replaceWith(stale);
            document.querySelector('.ct-pager button').disabled = true;
        };
    }""", [markup(26), markup(51)])
    log = dict(day=initial, pages=[])
    with TemporaryDirectory() as tmp, patch.object(c, 'open_table', return_value=frame):
        window.collect(page, initial, Path(tmp), log, only={first, second})
        print('later target', [(d, e.get('games'), e.get('error')) for d,e in log['future'].items()])
        assert log['future'][first].get('games') == 25
        assert (Path(tmp)/'future'/first/'snapshot.json').exists()
        assert log['future'][second].get('error') == 'unchanged_table'
        assert not (Path(tmp)/'future'/second/'snapshot.json').exists()
