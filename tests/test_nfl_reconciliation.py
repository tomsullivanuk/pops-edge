"""Synthetic split execution and warning regressions for both season callers."""
import unittest
from decimal import Decimal
from pathlib import Path

import nfl_accounting as accounting
import nfl_season_board as board

from test_nfl_split_openings import split, encoded, AT

TICKER = 'KXNFLGAME-26SEP10NEMIN-MIN'


class ReconciliationTests(unittest.TestCase):
    def test_one_purchase_three_fills(self):
        trades, pnl = split()
        for row in trades:
            row['Market_Ticker'] = TICKER
        for row in pnl:
            row['market_ticker'] = TICKER
        records, issues = accounting.reconcile(*encoded(trades, pnl), AT)
        self.assertEqual(issues, [])
        self.assertEqual(len(records), 1)
        lots = records[0]['lots']
        self.assertEqual(len(lots), 3)
        rows = [dict(ticker=records[0]['ticker'], side=lot['side'], opened=lot['opened'],
                     risk=Decimal(lot['cost']) + Decimal(lot['opening_fee']),
                     profit=Decimal(lot['profit'])) for lot in lots]
        self.assertEqual(accounting.purchases(rows), (1, Decimal('-1')))
        self.assertEqual(accounting.summarize(rows)[:2], (Decimal('4.9950'), Decimal('-4.9950')))

    def test_warning_and_clean_notice(self):
        note = dict(ticker=TICKER, reason='No closed position in selected P&L window; open balance unconfirmed')
        for flag, settled, other in [(False, False, False), (True, False, False),
                                      (False, True, False), (False, False, True)]:
            issues = [note] + ([dict(ticker=TICKER, reason='Ambiguous fill')] if other else [])
            trade = dict(ticker=TICKER, needs_review=flag, settlement_seen=settled)
            result = dict(activity=dict(trades=[trade]), diagnostics=issues[:])
            board.separate_accounting_notes(result, issues)
            warn = flag or settled or other
            self.assertEqual(result['diagnostics'], issues if warn else [])
            self.assertEqual(result['accounting_notes'], [] if warn else [note])
            candidate = dict(season=2026, updated_at='2026-09-09T14:51:00Z', rows=[
                dict(week=1, home='MIN', away='NE', neutral=False, home_win='69.9%', away_win='29.6%')])
            view = board.assemble(Path('/unused'), [], candidate, now='2026-09-10T20:00:00Z')
            view.update(accounting_enabled=True, diagnostics=result['diagnostics'],
                        accounting_notes=result['accounting_notes'])
            html = board.render(view)
            self.assertEqual('Some saved history, accounting or official results could not be verified.' in html, warn)
            if other:
                self.assertIn('Ambiguous fill', html)

    def test_select_before_parsing_and_never_fallback_from_bad_latest(self):
        import tempfile
        from test_nfl_refresh import workbook
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def save(raw, at):
                digest = board.source.digest(raw)
                folder = root / 'forecasts/sources' / digest
                folder.mkdir(parents=True)
                (folder / 'source.xlsx').write_bytes(raw)
                receipt = dict(source_sha256=digest, imported_at=at)
                (folder / 'receipt.json').write_bytes(board.source.encode(receipt))
                return folder
            save(b'legacy layout', '2026-09-08T10:00:00Z')
            latest = save(workbook(), '2026-09-10T15:00:00Z')
            self.assertEqual(board.season_candidate(root, AT)['season'], 2026)
            (latest / 'source.xlsx').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'identity'):
                board.season_candidate(root, AT)
            save(b'conflict', '2026-09-10T10:00:00-05:00')
            with self.assertRaisesRegex(ValueError, 'Ambiguous'):
                board.season_candidate(root, AT)

    def test_conflicting_activity_never_selected_by_path(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pairs = []
            for name, at in [('first', AT), ('second', '2026-09-14T19:00:00-05:00')]:
                folder = root / name
                (folder / 'inputs').mkdir(parents=True)
                raw = name.encode()
                (folder / 'inputs/activity.csv').write_bytes(raw)
                activity = dict(imported_at=at, source_sha256=board.source.digest(raw))
                pairs.append((folder, dict(season=2026, activity=activity)))
            for order in (pairs, pairs[::-1]):
                folders, snapshots = zip(*order)
                with self.assertRaisesRegex(ValueError, 'Conflicting activity'):
                    board._latest_activity(root, snapshots, folders, 2026, AT)

    def test_trade_only_import_is_informational_until_settlement(self):
        notice = dict(ticker=TICKER, reason='No closed position in selected P&L window; open balance unconfirmed')
        problem = dict(ticker=TICKER, reason='Missing or ambiguous closing execution')
        self.assertEqual(accounting.review_items([notice, problem], {}), [problem])
        self.assertEqual(accounting.review_items([notice], dict(settled={TICKER})), [notice])
