import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

import nfl_accounting as accounting
import nfl_season_board as board
from nfl_activity import transaction_map, transaction_games
from test_nfl_accounting import fixtures, encoded, AT

GAME = dict(game_id='old', week=1, away='JAX', home='LAR', kickoff='2026-09-11T00:35:00Z')
TICKER = 'KXNFLGAME-26SEP10JACLAR-LAR'


class TransactionIdentity(unittest.TestCase):
    def test_both_codes_and_both_sides(self):
        m = transaction_map([GAME])
        for code in ('JAC','JAX'):
            self.assertEqual(m[f'KXNFLGAME-26SEP10{code}LAR-{code}']['yes_team'], 'JAX')
            self.assertEqual(m[f'KXNFLGAME-26SEP10{code}LAR-LAR']['opponent'], 'JAX')
        home = transaction_map([dict(GAME, home='JAX', away='LAR')])
        self.assertEqual(home['KXNFLGAME-26SEP10LARJAC-JAC']['yes_team'], 'JAX')

    def test_identity_is_exact(self):
        m = transaction_map([GAME])
        for wrong in ('26SEP11JACLAR-LAR','26SEP10LARJAC-LAR','26SEP10JACLAR-JAX',
                      '26SEP10JACLAR-SEA','26SEP10JAGLAR-LAR'):
            self.assertNotIn('KXNFLGAME-'+wrong, m)
        self.assertFalse(transaction_map([GAME, dict(GAME, game_id='other')]))
        self.assertFalse(transaction_map([GAME, dict(GAME, home='SEA')]))
        self.assertFalse(transaction_map([dict(GAME,kickoff=None)]))
        self.assertFalse(transaction_games({1:dict(error='conflict', games=[GAME])}))

    def test_older_wager_survives_later_workbook_without_inventing_forecast(self):
        trades,pnl = fixtures()
        for row in trades:
            row['Market_Ticker'] = TICKER
            if row['type']=='Trade':
                row['Fee_In_Dollars'] = '0'+row['Fee_In_Dollars']
        pnl[0]['market_ticker'] = TICKER
        candidate = dict(season=2026, updated_at=AT, rows=[dict(week=14,home='SEA',away='NE',
                         neutral=False,home_win='60.0%',away_win='40.0%')])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            accounting.save(root,*encoded(trades,pnl),AT)
            with patch.object(board.completion,'latest',return_value=({1:dict(games=[GAME])},[])):
                view = board.assemble(root, [], candidate, now=AT)
            self.assertEqual([g['week'] for g in view['games']],[14])
            self.assertEqual([(x['game_id'],x['team'],x['ticker']) for x in view['accounting']],
                             [('old','JAX',TICKER)])
            self.assertEqual([x['game_id'] for x in view['activity']['trades']],['old','old'])
            self.assertEqual(view['activity']['trades'][0]['team'],'JAX')
            self.assertEqual(view['activity']['settlement_events'][0]['game_id'],'old')
            html = board.render(view)
            self.assertEqual(html.count('Verified transactions without a matching season row'), 1)
            self.assertEqual(html.count('Net profit +$15.45'), 1)
            with patch.object(board.completion,'latest',return_value=({},[])):
                missing = board.assemble(root, [], candidate, now=AT)
            self.assertFalse(missing['accounting'])
            self.assertTrue(any(d.get('ticker')==TICKER for d in missing['diagnostics']))

    def test_cross_week_exclusions_do_not_rehabilitate_other_collisions(self):
        independent = dict(GAME, game_id='free', away='NE', home='SEA')
        for claim in (dict(GAME, week=2, away='SEA'), dict(GAME, week=2, game_id='other')):
            first = dict(games=[GAME, independent])
            second = dict(error='receipt damaged', contested_claims=[claim])
            for observations in ({1:first, 2:second}, {2:second, 1:first}):
                mapped = transaction_map(transaction_games(observations))
                self.assertEqual(mapped, transaction_map([independent]))
                self.assertNotIn(TICKER, mapped)
                self.assertNotIn(TICKER.replace('JAC','JAX'), mapped)

    def test_unresolved_result_can_only_offer_an_agreed_identity(self):
        disputed = dict(error='different scores', games=[GAME], contested_claims=[GAME])
        self.assertFalse(transaction_games({1:disputed}))
        disputed['transaction_identities'] = [GAME]
        self.assertEqual(transaction_map(transaction_games({1:disputed}))[TICKER]['game_id'], 'old')
