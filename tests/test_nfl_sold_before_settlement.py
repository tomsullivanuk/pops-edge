"""A fully sold position can retain both gross quantities on a zero-payout row."""
from decimal import Decimal
from tempfile import TemporaryDirectory
import unittest

import nfl_accounting as ledger
from test_nfl_accounting import AT, GAME, encoded, fixtures
from test_nfl_split_openings import split


class SoldBeforeSettlement(unittest.TestCase):
    def sale(self, side, yes, no, paid='0', outcome='no'):
        activity, pnl = fixtures()
        if side == 'yes':
            activity[0].update(Direction='Yes', Price_In_Cents='36')
            activity[1].update(Direction='No', Price_In_Cents='96')
            pnl[0]['side'] = 'yes'
        activity[2].update(Yes_Contracts_Owned=yes, No_Contracts_Owned=no,
                           Profit_In_Dollars=paid, Result=outcome)
        return activity, pnl

    def test_balanced_sale_is_paid_only_once(self):
        for side in ('yes', 'no'):
            for result in ('yes', 'no'):
                with self.subTest(side=side, result=result):
                    pair = self.sale(side, '26.580', '26.58', outcome=result)
                    records, issues = ledger.reconcile(*encoded(*pair), AT)
                    self.assertFalse(issues)
                    lot, = records[0]['lots']
                    self.assertEqual(lot['kind'], 'sale')
                    self.assertEqual(Decimal(lot['proceeds']), Decimal('25.5168'))
                    self.assertEqual(Decimal(lot['profit']), Decimal('15.4478'))

    def test_contradiction_within_pair(self):
        for args in [('26.58', '26.57'), ('26.57', '26.57'), ('26.58', ''),
                     ('26.58', '26.58', '1'), ('26.58', '26.58', '0', 'unknown')]:
            with self.subTest(args=args):
                pair = self.sale('no', *args)
                records, issues = ledger.reconcile(*encoded(*pair), AT)
                self.assertFalse(records)
                self.assertTrue(issues)
        activity, pnl = split()
        activity[1].update(Yes_Contracts_Owned='14.90')
        self.assertFalse(ledger.reconcile(*encoded(activity, pnl), AT)[0])

    def test_rolling_sale_repeat_and_conflict(self):
        for side in ('yes', 'no'):
            for reverse in (False, True):
                for qty in ('26.58', '26.57'):
                    with self.subTest(side=side, reverse=reverse, qty=qty), TemporaryDirectory() as tmp:
                        activity, pnl = self.sale(side, '26.58', '26.58')
                        event = dict(activity[2], Yes_Contracts_Owned=qty, No_Contracts_Owned=qty)
                        pairs = [(activity, pnl), ([event], [])]
                        if reverse:
                            pairs.reverse()
                        for pair, at in zip(pairs, [AT, '2026-09-16T00:00:00Z']):
                            ledger.save(tmp, *encoded(*pair), at)
                        lots, issues = ledger.load(tmp, [GAME], '2026-09-17T00:00:00Z')
                        self.assertEqual(len(lots), int(qty == '26.58'))
                        self.assertEqual(bool(issues), qty != '26.58')
