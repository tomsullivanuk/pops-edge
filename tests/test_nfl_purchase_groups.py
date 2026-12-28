from pathlib import Path
from decimal import Decimal as D
import unittest
from unittest.mock import patch
import nfl_wagers as w

OPEN = '2026-09-09T21:52:59Z'
GAME = dict(home='SEA',away='NE',kickoff='2026-09-09T23:20:00Z',week=1,game_id='g',neutral=False)
LOT = dict(game_id='g',ticker='market',side='yes',team='SEA',yes_team='SEA',opened=OPEN,
           cost='1.00',profit='2',quantity='3',opening_fee='0',closing_fee='0',kind='settlement')


class PurchaseGroups(unittest.TestCase):
    def test_kickoff_boundary_and_missing_time(self):
        self.assertEqual(w.classify(LOT,GAME,None)[0],'unverified')
        self.assertEqual(w.classify(LOT,dict(GAME,kickoff=None),None)[0],'unknown')
        for t in [GAME['kickoff'],'2026-09-09T23:20:02Z']:
            self.assertEqual(w.classify(dict(LOT,opened=t),GAME,None)[:2],('live',None))

    def test_proxy_and_late_receipt_stay_unverified(self):
        earlier = w.instant('2026-09-09T20:00:00Z')
        row = dict(home_win='70.0%',away_win='30.0%',neutral=False)
        for available, proxy in [(earlier,True),(w.instant(OPEN),False)]:
            self.assertEqual(w.classify(LOT,GAME,[(earlier,available,row,proxy)])[0],'unverified')
        self.assertEqual(w.classify(LOT,GAME,[(earlier,earlier,row,False)])[0],'verified')

    def test_split_and_shared_game(self):
        first = dict(LOT,group='verified',risk=D(1),profit=D(2))
        second = dict(first,group='live',opened=GAME['kickoff'],profit=D(-1))
        rows = [first, first, second]
        self.assertEqual(w.purchases(rows),(2,D('.5')))
        text = w.breakdown(rows,2026,'date')
        self.assertIn('All closed singles</a></td><td>1</td><td>2</td>',text)

    def test_filter_preserves_total_and_separates_live(self):
        lots=[LOT,dict(LOT,opened=GAME['kickoff'],profit='-1')]
        with patch.object(w.completion,'latest',return_value=({1:{'games':[GAME]}},[])), \
             patch.object(w.accounting,'load',return_value=(lots,[])), \
             patch.object(w,'forecast_history',return_value=w.defaultdict(list)):
            for key,reason in [('live','At or after scheduled kickoff'),('unverified','No verified forecast before fill')]:
                page=w.render(Path('.'),dict(group=[key],sort=['profit'])).decode()
                self.assertIn('2 closed lots across 1 game',page)
                ledger=page.split('id="ledger"')[1]
                self.assertIn(reason,ledger)
                self.assertEqual(ledger.count('NE at SEA'),1)

    def test_entry_band_uses_exact_all_in_difference(self):
        for edge, expected in [('.05', 'At least 5¢'), ('.049999', '0 to under 5¢'),
                               ('0', '0 to under 5¢'), ('-.0001', 'Below 0¢')]:
            self.assertEqual(w.entry_band(D(edge)), expected)

    def test_split_closes_at_threshold_and_separate_purchase_same_game(self):
        first = dict(LOT, quantity='1', value=D('.50'), risk=D('.46'), profit=D('.14'), kind='sale')
        rest = dict(first, quantity='2', risk=D('.89'), profit=D('1.11'), kind='settlement')
        later = dict(first, opened='2026-09-09T22:00:00Z', risk=D('.51'), profit=D('-.51'))
        rows = [first, later, rest]
        bands = w.purchase_bands(rows)
        self.assertEqual(bands[w.BANDS[0]], [first, rest])
        self.assertEqual(bands[w.BANDS[2]], [later])
        self.assertEqual(w.summarize([r for group in bands.values() for r in group]), w.summarize(rows))
        for value in (None, D('.49')):
            self.assertFalse(w.purchase_bands([first, dict(rest, value=value)]))

    def test_navigation_is_nfl_only_and_rejects_invalid_group(self):
        from performance_reader import navigation
        self.assertIn('/wagers/nfl', navigation('nfl', 'bet'))
        self.assertNotIn('/wagers/nfl', navigation('mlb', 'performance'))
        page = w.render(Path('.'), {'group': ['combos']}).decode()
        self.assertIn('Invalid ledger group', page)
        self.assertNotIn('Wager ledger', page)
