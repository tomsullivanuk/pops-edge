"""Financial evidence must survive rolling exports without leaking onto another game."""
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import nfl_accounting as ledger
import nfl_season_board as season
from nfl_refresh import Workflow
from test_nfl_accounting import AT, GAME, TICKER, encoded, fixtures
from test_nfl_split_openings import split

LATER = '2026-09-16T00:00:00Z'
END = '2026-09-17T00:00:00Z'
OFFICIAL = dict(GAME, week=1, season=2026, neutral=False, status='SCHEDULED')


def activity(factory=fixtures):
    rows, pnl = factory()
    for r in rows:
        if r['type'] == 'Trade':
            r['Fee_In_Dollars'] = '0' + r['Fee_In_Dollars']
        elif r['type'] == 'Settlement':
            r.update(Yes_Contracts_Owned='0', No_Contracts_Average_Price_In_Cents='32')
            r.setdefault('No_Contracts_Owned', '0')
    return rows, pnl


class AccountingBoundaries(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workflow = Workflow(tmp.name)
        self.root = self.workflow.data

    def ingest(self, rows, pnl, at=AT):
        for name, raw in zip(('activity.csv', 'pnl.csv'), encoded(rows, pnl)):
            (self.workflow.inbox / name).write_bytes(raw)
        files = {f['name']: dict(id=f['id']) for f in self.workflow.catalog()['files']}
        with patch('nfl_refresh.kalshi.utc', return_value=at), \
                patch('nfl_refresh.kalshi.capture', side_effect=AssertionError('prices')), \
                patch('nfl_refresh.schedule.capture', side_effect=AssertionError('schedule')):
            return self.workflow.update_accounting(dict(activity=files['activity.csv'], pnl=files['pnl.csv']))

    def view(self, home='LAR', disputed=False):
        candidate = dict(season=2026, updated_at=AT, rows=[dict(
            week=1, home=home, away='SF', neutral=False, home_win='58%', away_win='42%')])
        game = season.assemble(self.root, [], candidate, now=END)['games'][0]
        game.update(game_id='g', kickoff=GAME['kickoff'])
        snap = dict(season=2026, generated_at=AT, games=[game], forecast_updated_at=AT,
                    capture_started_at=AT, capture_completed_at=AT, guards={'quote_seconds': 300})
        obs = (dict(error='scores disagree', transaction_identities=[OFFICIAL]) if disputed else
               dict(games=[OFFICIAL], outcomes={'g': dict(state='scheduled')}))
        with patch.object(season.completion, 'latest', return_value=({1: obs}, [])), \
                patch.object(season.board, 'replay', return_value=snap):
            return season.assemble(self.root, ['snapshot'], candidate, now=END)

    def test_f1_reused_id_does_not_attach_to_wrong_opponent(self):
        self.ingest(*activity())
        view = self.view('SEA')
        self.assertEqual(len(view['accounting']), 1)
        html = season.render(view)
        table = html.split('<tbody', 1)[1].split('</table>', 1)[0]
        self.assertIn('SF at SEA', table)
        for text in ('Profit +$15.45', 'NO LAR', 'YES LAR', TICKER, '$10.00'):
            self.assertNotIn(text, table)
        self.assertEqual(html.count('Net profit +$15.45'), 1)
        self.assertIn('Verified transactions without a matching season row', html)
        for disputed in (False, True):
            matched = self.view(disputed=disputed)
            rendered = season.render(matched)
            self.assertEqual(rendered.count('Profit +$15.45'), 1)
            self.assertNotIn('Verified transactions without', rendered)
            if disputed:
                self.assertFalse(matched['games'][0]['completed'])
                self.assertEqual(matched['ranked_games'], 0)

    def test_f2_losing_quantity_mismatch_with_zero_proceeds(self):
        rows, pnl = activity(split)
        rows[1]['No_Contracts_Owned'] = '1.00'
        self.assertEqual(self.ingest(rows, pnl)['state'], 'attention')
        view = self.view()
        self.assertFalse(view['accounting'])
        self.assertTrue(any(x.get('ticker') == TICKER and 'quantity' in x['reason']
                            for x in view['diagnostics']))

    def test_f2_sold_contracts_are_excluded_from_settlement(self):
        rows, pnl = activity()
        # Sell 10, then settle the remaining 16.58 winning NO contracts.
        rows[1].update(Amount_In_Dollars='10')
        rows[2].update(No_Contracts_Owned='16.58', Profit_In_Dollars='16.58')
        pnl[0].update(quantity_fp='10', open_fees_dollars='.16',
                      realized_pnl_without_fees_dollars='6', realized_pnl_with_fees_dollars='5.7685')
        pnl.append(dict(pnl[0], quantity_fp='16.58', open_fees_dollars='.2687',
                        exit_price_dollars='1', close_fees_dollars='0', close_timestamp=rows[2]['Original_Date'],
                        realized_pnl_without_fees_dollars='10.6112', realized_pnl_with_fees_dollars='10.3425'))
        records, issues = ledger.reconcile(*encoded(rows, pnl), AT)
        self.assertFalse(issues)
        self.assertEqual([x['kind'] for x in records[0]['lots']], ['sale', 'settlement'])
        rows[2]['No_Contracts_Owned'] = '0'
        self.assertFalse(ledger.reconcile(*encoded(rows, pnl), AT)[0])

    def test_f3_only_equivalent_earlier_settlement_can_be_reused(self):
        for change in ('market', 'order', 'account', 'duplicate', 'equal', 'later', 'equivalent'):
            with self.subTest(change=change), TemporaryDirectory() as directory:
                root = Path(directory)
                rows, pnl = activity(split)
                first = {'equal': LATER, 'later': END}.get(change, AT)
                ledger.save(root, *encoded(rows, pnl), first)
                reduced = [r for r in reversed(rows) if r['type'] != 'Settlement']
                if change == 'market':
                    for r in reduced:
                        r['Market_Id'] = 'other'
                elif change == 'order':
                    reduced[-1]['Status'] = 'Cancelled'
                elif change == 'account':
                    for r in pnl:
                        r['subtrader_id'] = 'other'
                elif change == 'duplicate':
                    reduced.append(reduced[0])
                ledger.save(root, *encoded(reduced, pnl[::-1]), LATER)
                def hashes():
                    return {p: sha256(p.read_bytes()).digest() for p in root.rglob('*') if p.is_file()}
                before = hashes()
                lots, issues = ledger.load(root, [GAME], END)
                self.assertEqual(before, hashes())
                if change == 'equivalent':
                    self.assertFalse(issues)
                    self.assertEqual(len(lots), 3)
                    self.assertEqual(sum(Decimal(l['profit']) for l in lots), Decimal('-4.9950'))
                    self.assertEqual(sum(Decimal(l['cost']) + Decimal(l['opening_fee']) for l in lots),
                                     Decimal('4.9950'))
                else:
                    self.assertFalse(lots)
                    self.assertTrue(issues)

    def test_f4_rolling_activity_cannot_erase_unresolved_settlement(self):
        rows, pnl = activity()
        self.assertEqual(self.ingest(rows, [])['state'], 'attention')
        self.assertEqual(self.ingest(rows[:1], [], LATER)['state'], 'attention')
        view = self.view()
        self.assertTrue(any(i.get('ticker') == TICKER for i in view['diagnostics']))
        self.assertFalse(view['accounting_notes'])
        self.assertIn('Settlement recorded without a reconciled close', season.render(view))
        self.assertEqual(self.ingest(rows, pnl, END)['state'], 'complete')
        resolved = self.view()
        self.assertFalse(resolved['diagnostics'])
        self.assertEqual(len(resolved['accounting']), 1)

    def test_f5_duplicate_trade_only_import(self):
        rows, _ = activity()
        self.assertEqual(self.ingest(rows[:1], [])['state'], 'complete')
        self.assertEqual(len(self.view()['accounting_notes']), 1)
        status = self.ingest(rows[:1] * 2, [], LATER)
        self.assertEqual(status['state'], 'attention')
        self.assertIn('duplicate', status['message'].lower())
        view = self.view()
        self.assertFalse(view['accounting'])
        self.assertIn('Duplicate', season.render(view))

    def test_f5_distinct_split_trades_are_informational(self):
        rows, _ = activity(split)
        self.assertEqual(self.ingest(rows[2:], [])['state'], 'complete')
        self.assertEqual(len(self.view()['accounting_notes']), 1)
