import unittest
from itertools import permutations
from test_nfl_accounting import fixtures, encoded, AT, TICKER
import nfl_accounting as accounting


def split():
    trades, pnl = fixtures()
    order = dict(type='Order', Market_Ticker=TICKER, Market_Id='m', Status='Filled',
                 Original_Date=trades[0]['Original_Date'], Filled='14.90', Remaining='0')
    result = [order, dict(trades[2], Result='yes', No_Contracts_Owned='14.90')]
    lots = []
    for q, fee, precise, cost, loss in [('1','.01','.0153','.32','.3353'),
                                         ('6.76','.10','.1030','2.1632','2.2662'),
                                         ('7.14','.10','.1087','2.2848','2.3935')]:
        result.append(dict(trades[0], Market_Id='m', Amount_In_Dollars=q, Fee_In_Dollars=fee, Price_In_Cents='68'))
        lots.append(dict(pnl[0], quantity_fp=q, entry_price_dollars='.32', exit_price_dollars='0',
                         open_fees_dollars=precise, close_fees_dollars='0',
                         close_timestamp='2026-09-11T03:30:54Z',
                         realized_pnl_without_fees_dollars='-'+cost, realized_pnl_with_fees_dollars='-'+loss))
    return result, lots


class SplitOpeningTests(unittest.TestCase):
    def test_unique_fills_independent_of_order(self):
        trades, lots = split()
        for order in permutations(lots):
            records, issues = accounting.reconcile(*encoded(trades, order), AT)
            self.assertFalse(issues, issues)
            self.assertEqual(len(records[0]['lots']), 3)

    def test_ambiguous_or_partial_order_excluded(self):
        for index, changes in [(0,dict(Filled='15')), (0,dict(Remaining='1')), (0,dict(Status='Cancelled')),
                               (2,dict(Market_Id='other')), (2,dict(Fee_In_Dollars='.02')),
                               (2,dict(Price_In_Cents='69')), (2,dict(Original_Date='2026-09-09T21:54:18.500Z'))]:
            trades, lots = split()
            trades[index].update(changes)
            records, issues = accounting.reconcile(*encoded(trades,lots), AT)
            self.assertFalse(records)
            self.assertTrue(issues)
