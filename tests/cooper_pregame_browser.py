"""Opt-in, network-denied Chrome exercise of today's ordinary table only."""
from unittest.mock import patch
from tests.test_cooper_pregame import Pilot
from cooper_pregame import collect_today


def exercise(page):
    case = Pilot()
    case.setUp()
    try:
        page.set_content('<iframe width="800" height="420"></iframe>')
        frame = page.frames[1]
        table = case.raw.split(b'\r\n\r\n')[1].decode().replace(
            '</select>', '<option value="2027-01-02">Tomorrow</option></select>', 1)
        frame.set_content('Upcoming games<button aria-pressed="true">Table</button>' + table)
        frame.evaluate("""() => {
            window.actions = [];
            document.querySelector('select').onchange = e => actions.push(e.target.value);
        }""")
        case.visit = lambda directory, log: collect_today(page, directory, log)
        with patch('cooper_capture.now', return_value=case.now.isoformat()):
            state = case.tick()
        assert frame.evaluate('actions') == []
        assert state['observations'] == state['paired'] == 3, state
        assert not list(case.store.rglob('future'))
        print('PASS ordinary Chrome game day, three sealed pairs, zero date changes')
    finally:
        case.doCleanups()
