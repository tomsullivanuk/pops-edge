"""Presentation restores navigation without changing financial authority."""
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import re
import unittest
from unittest.mock import patch
import nfl_live
import nfl_season_board as season
from performance_reader import navigation, page


class ReaderUX(unittest.TestCase):
    def test_common_navigation_and_workspace_actions(self):
        for sport, area in [('nfl', 'bet'), ('nfl', 'performance'), ('mlb', 'bet'), ('operations', 'operations')]:
            html = navigation(sport, area)
            for url in ('/mlb', '/ncaa', '/operations'):
                self.assertIn(url, html)
            self.assertEqual(html.count('<header '), 1)
        workspace = navigation('nfl', 'bet')
        for id in ('sheetTab', 'importTab', 'tabNote'):
            self.assertEqual(workspace.count('id="'+id+'"'), 1)
        self.assertIn('aria-pressed=', workspace)
        self.assertIn(b'pe-site', page('nfl', '<h1>Report</h1>'))

    def test_unmatched_history_is_secondary_and_totals_remain_complete(self):
        candidate = dict(season=2026, updated_at='2026-09-09T14:51:00Z', rows=[
            dict(week=1,home='SEA',away='NE',neutral=False,home_win='69.9%',away_win='29.6%')])
        data = season.assemble(Path('/unused'), [], candidate, now='2026-09-10T20:00:00Z')
        lot = dict(game_id='historical',team='SF',ticker='raw-historical-id',side='yes',
                   cost='8.00', opening_fee='0.20', proceeds='15.00', closing_fee='0.10',
                   profit='6.70',quantity='15',opened='2026-09-01T12:00:00Z',
                   yes_team='SF',market_id='m',closed='2026-09-02T12:00:00Z',kind='sale')
        data.update(accounting_enabled=True, accounting=[lot])
        before = deepcopy(data)
        with patch('nfl_accounting.purchase_key', return_value=('purchase',)):
            html = season.render(data)
        self.assertEqual(data, before)
        self.assertIn('Closed cost $8.20', html)
        self.assertIn('Gross proceeds $15.00', html)
        self.assertIn('Realized profit +$6.70', html)
        history = re.search(r'<details class="accounting-history">.*?</details>', html, re.S)[0]
        self.assertNotIn(' open', history.split('>')[0])
        self.assertIn('raw-historical-id', history)
        self.assertGreater(html.index(history), html.index('</table>'))
        self.assertNotIn('raw-historical-id', html[:html.index('</table>')])
        for id in ('seasonWeek', 'seasonTeam', 'positive', 'omitCompleted'):
            self.assertIn('id="'+id+'"', html)

    def test_expired_forecast_explained_without_relaxing_guards(self):
        data = dict(games=[], forecast_updated_at='2026-12-22T23:25:00Z',generated_at='2026-12-31T01:00:00Z')
        html = "let col=6,desc=true;const sorted=[...groups];document.querySelectorAll('th').forEach<p class=\"comparison-note\">Difference filters</p></body>"
        pages = {}
        with patch('nfl_live.sheet_rows', return_value=[]):
            result = nfl_live.bind(html, data, pages)
        self.assertIn('passed its eight-day validity limit', result)
        self.assertIn('A newer verified forecast is required', result)
        self.assertEqual(list(pages.values()), [[]])
