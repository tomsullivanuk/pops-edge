import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from decimal import Decimal as D
import nfl_strategy as s

def stamp(hour):
    return f'2026-12-19T{hour:02d}:00:00Z'

START=s.instant(stamp(2))
NOW=s.instant(stamp(20))

def sample(hour=3, price='0.53', qty='100'):
    at=stamp(hour)
    offer=dict(usable=True,book_received_at=at,quantity=qty,yes_team='SEA',ticker='market',side='yes',
               cost=s.board.one_contract_cost(price))
    outcome=dict(team='SEA',best=offer,payout={'central':'0.60'})
    game=dict(game_id='id',week=15,away='SEA',home='PHI',kickoff=stamp(15),
              status='SCHEDULED',outcomes=[outcome])
    return dict(games=[game],season=2026,week=15,generated_at=at,capture_started_at=at,
                forecast_updated_at=stamp(0),forecast_verified_at=stamp(1))

def run(*boards):
    return s.simulate([(str(i),b) for i,b in enumerate(boards)],START,NOW)[0]

class PaperTests(unittest.TestCase):
    def test_first_entry_per_book_and_repeated_input(self):
        a,b,c=sample(),sample(4,'0.48'),sample(5,'0.43')
        result=run(c,b,a,a,c)
        self.assertEqual([result[k,'id']['price'] for k in (5,10,15)],list(map(D,['.53','.48','.43'])))
        self.assertEqual(s.totals([result[5,'id']])['cash'],995)
        self.assertIsNone(s.totals([result[5,'id']])['roi'])

    def test_cutoffs_depth_and_proxy(self):
        self.assertFalse(run(sample(1),sample(15),sample(16),sample(qty='1'),
                             dict(sample(),forecast_time_basis='proxy'),sample(price='0.54')))
        self.assertEqual(len(run(sample(price='0.40'))),3)

    def test_tie_win_loss_and_pending(self):
        for hs,away,rate in [(2,2,'.5'),(2,3,'1'),(2,0,'0')]:
            b=sample()
            entry=run(b)
            s.settle(entry,[])
            self.assertIsNone(entry[5,'id']['net'])
            o=dict(state='final',home_score=hs,away_score=away,start=stamp(15))
            s.settle(entry,[(NOW,b['games'],{'id':o})])
            row=entry[5,'id']
            self.assertEqual(row['net'],row['quantity']*D(rate)-5)
            totals=s.totals([row])
            self.assertEqual(totals['cash'],1000+row['net'])
            self.assertEqual(totals['roi'],row['net']/5)

    def test_equal_time_conflict(self):
        with self.assertRaises(ValueError):run(sample(),sample(price='0.50'))

    def test_entry_at_actual_start_rejected(self):
        b=sample()
        with self.assertRaises(ValueError):
            s.settle(run(b),[(NOW,b['games'],{'id':dict(state='final',start=stamp(3))})])

    def test_no_reset_or_backfill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            s.activate(root,stamp(2))
            with self.assertRaises(FileExistsError):s.activate(root,stamp(3))
            self.assertEqual(s.activation(root,NOW),START)
            path=root/'strategy/activation.json'
            path.write_bytes(path.read_bytes().replace(b'2026-',b'2025-'))
            with self.assertRaises(ValueError):s.activation(root,NOW)

    def test_both_refresh_paths_and_partial_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            other=root/'extra'
            name='board-'+'1'*32
            for store,sub in [(root,'refreshes'),(other,'attempts')]:
                path=store/sub/'x'
                path.mkdir(parents=True)
                (path/'started.json').write_bytes(s.source.encode(dict(at=stamp(2),started_at=stamp(2))))
                (store/'boards'/name).mkdir(parents=True)
                item=dict(board=name,week=15)
                if sub=='attempts':
                    result=dict(**item,completed_at=stamp(4),state='complete',attempt='x')
                    fn='complete.json'
                else:
                    result=dict(at=stamp(4),completed=[item],failures=[{}])
                    fn='partial.json'
                (path/fn).write_bytes(s.source.encode(result))
            counts=s.Counter()
            with patch.object(s.board,'replay',return_value=sample()) as replay:
                boards=list(s.captures(root,other,START,NOW,counts))
                self.assertEqual(replay.call_count,2)
                self.assertEqual(counts['failed'],1)
                self.assertEqual(len(s.simulate(boards,START,NOW)[0]),1)
                self.assertFalse(list(s.captures(root,other,s.instant(stamp(5)),NOW,counts)))

    def test_dashboard_and_navigation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            s.activate(root,stamp(2))
            with patch.object(s.source,'now',return_value=stamp(20)):
                page=s.render(root).decode()
                self.assertIn('Tracking is active',page)
                self.assertEqual(page.count('$1000.00')+page.count('$1,000.00'),3)
                self.assertIn('/strategy/nfl',page)
                self.assertIn('No real orders',page)

    def test_mutation_cannot_reuse_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            f=folder/'comparison.json'
            f.write_bytes(b'original')
            with patch.object(s.board,'replay',return_value=sample()) as replay:
                for _ in range(2):s.checked_board(folder,s.fingerprint(folder))
                self.assertEqual(replay.call_count,1)
                f.write_bytes(b'modified')
                replay.side_effect=ValueError('bad digest')
                with self.assertRaises(ValueError):s.checked_board(folder,s.fingerprint(folder))
