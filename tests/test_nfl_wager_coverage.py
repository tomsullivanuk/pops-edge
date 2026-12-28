import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import nfl_wagers as wagers
from test_nfl_accounting import fixtures, encoded, TICKER, AT, GAME
from nfl_accounting import save
from nfl_refresh import Workflow
from nfl_inbox import newest


class WagerCoverageTests(unittest.TestCase):
    def test_split_order_uses_one_weighted_band(self):
        from test_nfl_split_openings import split

        trades, pnl = split()
        trades[2]['Price_In_Cents'] = '67'
        pnl[0].update(entry_price_dollars='.33', realized_pnl_without_fees_dollars='-.33',
                      realized_pnl_with_fees_dollars='-.3453')
        game = dict(GAME, week=1, season=2026, neutral=False)
        early = wagers.instant('2026-09-09T20:00:00Z')
        for home, away, band, expected in [('61.4%', '38.5%', 1, '+$0.74'),
                                           ('61.0%', '39.0%', 0, '+$0.81')]:
            forecast = dict(home_win=home, away_win=away, neutral=False)
            history = {(1, 'LAR', 'SF'): [(early, early, forecast, False)]}
            for fills in (pnl, pnl[::-1]):
                with self.subTest(home=home, first=fills[0]['quantity_fp']), \
                     tempfile.TemporaryDirectory() as tmp, \
                     patch.object(wagers.completion, 'latest', return_value=({1: {'games': [game]}}, [])), \
                     patch.object(wagers.source, 'now', return_value=AT), \
                     patch.object(wagers, 'forecast_history', return_value=history):
                    root = Path(tmp)
                    save(root, *encoded(trades, fills), AT)
                    page = wagers.render(root, {}).decode()
                    self.assertIn('across the same 1 purchase,', page)
                    self.assertEqual(page.split('id="ledger"')[1].count('SF at LAR'), 3)
                    for i, label in enumerate(wagers.BANDS):
                        cells = page.split('<td>'+label+'</td>')[1].split('</tr>')[0]
                        values = (['1', '$5.01', expected, '-$5.01', '-100.0%'] if i == band
                                  else ['0', '$0.00', '—', '+$0.00', '—'])
                        self.assertEqual(cells, ''.join('<td>'+v+'</td>' for v in values))

    def test_freshness_and_settled_omission(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
                wagers.completion,'latest',return_value=({1:{'games':[dict(GAME,week=1,season=2026)]}},[])), patch.object(
                wagers.source,'now',return_value=AT):
            app = Workflow(tmp)
            trades, pnl = fixtures()
            activity, empty = encoded(trades, [])
            full = encoded(trades,pnl)[1]
            (app.inbox/'activity.csv').write_bytes(activity)
            path = app.inbox/'pnl.csv'
            path.write_bytes(empty)
            def page():
                return wagers.render(app.data,{},latest=newest(app.scan_inputs()[1])).decode()
            save(app.data,activity,empty,'2026-09-14T00:00:00Z')
            self.assertIn('Incomplete accounting',page())
            self.assertIn(TICKER,page())
            path.write_bytes(full)
            self.assertIn('has not been imported',page())
            self.assertEqual(len(list((app.data/'accounting').iterdir())),1)
            save(app.data,activity,full,AT)
            self.assertIn('1 closed lot',page())
            self.assertNotIn('Incomplete accounting',page())
            path.unlink()
            self.assertIn('Cannot verify',page())


class SinglesScopeTests(unittest.TestCase):
    def page(self, root, singles, combos):
        from nfl_refresh import handler
        from types import SimpleNamespace
        from unittest.mock import Mock

        extra = root/'additional'
        app = Workflow(root, comparison_store=extra)
        trades, pnl = fixtures() if singles else ([], [])
        for ticker in combos:
            a, p = fixtures()
            trades.extend(dict(row, Market_Ticker=ticker) for row in a)
            # Invalid financial details on unrelated markets must stay out of NFL review.
            pnl.append(dict(p[0], market_ticker=ticker, subtrader_id='other', quantity_fp='invalid'))
        activity, realized = encoded(trades, pnl)
        (app.inbox/'activity.csv').write_bytes(activity)
        (app.inbox/'pnl.csv').write_bytes(realized)
        save(app.data, activity, realized, AT)
        metadata = app.data/'combo-legs'/'historical.json'
        metadata.parent.mkdir()
        metadata.write_bytes(b'historical metadata')
        def history():
            return {f: f.read_bytes() for f in root.rglob('*') if f.is_file()}
        route = handler(app, 'test', root/'reports')
        before = history()
        request = SimpleNamespace(path='/wagers/nfl?season=2026&sort=profit',
                                  trusted=lambda: True, send=Mock())
        observation = {1: {'games': [dict(GAME, week=1, season=2026)]}}
        with patch.object(wagers.completion, 'latest', return_value=(observation, [])) as latest, \
             patch.object(wagers.source, 'now', return_value=AT):
            route.do_GET(request)
            latest.assert_called_once_with(app.data, 2026, AT, additional_root=extra)
        self.assertEqual(before, history())
        self.assertEqual(next(app.data.glob('accounting/*/activity.csv')).read_bytes(), activity)
        self.assertEqual(next(app.data.glob('accounting/*/pnl.csv')).read_bytes(), realized)
        status, body, mime = request.send.call_args.args
        self.assertEqual(status, 200)
        self.assertIn('text/html', mime)
        page = body.decode()
        self.assertIn('My Wagers · 2026 NFL singles', page)
        self.assertIn('Combos and other account activity are excluded', page)
        self.assertNotIn('Incomplete accounting', page)
        self.assertNotIn('Export freshness', page)
        self.assertNotIn('KXMVE', page)
        return page

    def test_mixed_export_has_identical_singles_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            single = self.page(Path(tmp)/'single', True, [])
            mixed = self.page(Path(tmp)/'mixed', True,
                              ['KXMVECROSSCATEGORY-A', 'KXMVESPORTSMULTIGAME-B'])
            self.assertIn('+$15.45', single)
            self.assertEqual(single, mixed)

    def test_combo_only_has_no_realized_singles_or_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = self.page(Path(tmp), False, ['KXMVESPORTSMULTIGAME-C'])
            self.assertIn('0 closed lots', page)
            self.assertIn('Realized net profit<b>—', page)
            self.assertIn('No closed singles', page)
