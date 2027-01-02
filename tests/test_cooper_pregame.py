"""Offline end-to-end planning, archived evidence and saved-market tests."""
import fcntl
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import cooper_pregame as p
from cooper_archive import read_page
from tests.test_cooper_offline import fake


def dt(hour, minute=10):
    return datetime(2027, 1, 1, hour, minute, tzinfo=p.CT)


def put(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))


class Pilot(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = self.root / 'COOPER-prospective/2027-01-01'
        for name in ['COOPER/lock', 'COOPER/enabled', 'COOPER/browser-recovery',
                     'recovery-3a/enabled', 'COOPER-prospective/enabled']:
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_text('1')
        self.pilot = self.root / 'NCAA-pilot-202612'
        self.now = dt(9)
        self.raw = b'Content-Type: text/html; charset=utf-8\r\n\r\n' + fake(3).replace(
            b'2026-12-22', b'2027-01-01')
        self.events = []
        csv = ['espn_id,program_id,location,display_name']
        for i in range(1, 4):
            event = dict(id=str(i), schedule='schedule-2027-01-01', neutral=False,
                         tip=dt(9+i, 0).isoformat(), status='STATUS_SCHEDULED', state='pre',
                         book='observed', match='exact', candidate_home_yes=str(i),
                         bid='.41', ask='.43')
            for j, side in enumerate(('away', 'home')):
                title = side + str(i)
                n = str(5000 + i*2 + j)
                self.raw = self.raw.replace(
                    ('data-tid="%s%d" title="%s"' % ('AB'[j], i, 'AB'[j])).encode(),
                    ('data-tid="%s" title="%s"' % (title, title)).encode())
                csv.append(f'{n},MBB-{n},{title},{title}')
                event[side] = dict(id=n, program_id='MBB-'+n, name=title, location=title)
            self.events.append(event)
        path = self.pilot / 'collector/ncaa_teams_2026_27.csv'
        path.parent.mkdir(parents=True)
        path.write_text('\n'.join(csv))
        self.digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.save()

    def save(self, name=None):
        run = self.pilot / 'archive' / (name or self.now.astimezone(p.UTC).strftime('%Y%m%dT%H0505Z-')+'a'*32)
        stamp = (self.now - timedelta(minutes=4)).isoformat()
        for e in self.events:
            e.update(observed=stamp, received=stamp)
        put(run / 'schedule-2027-01-01.json', dict(status=200, received=stamp,
            url='https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard?dates=20270101'))
        put(run / 'report.json', dict(version='ncaa-pilot-3', authority='none',
            finished=stamp, games=self.events, issues=[], days={'2027-01-01':3},
            registry_sha256=self.digest, markets={str(k):dict(status='active') for k in range(1,4)}))
        return run

    def visit(self, directory, log):
        games = read_page(self.raw, '.mhtml')[0]['games']
        day = log['day']
        path = directory / f'COOPER-{day}-01.mhtml'
        path.write_bytes(self.raw)
        live = dict(day=day, conference='', default_date=day,
                    ids=[[t[1] for t in g['teams']] for g in games],
                    rows=[list(g['cells']) for g in games])
        item = dict(file=path.name, sha256=hashlib.sha256(self.raw).hexdigest(),
                    live=live, positions='1-3', terminal=True, selected_date=day, rows=3,
                    received=self.now.isoformat())
        log.update(pages=[item], games=3)

    def tick(self):
        p.tick(self.root, lambda: self.now, self.visit)
        return p.status(self.root, self.now)

    def test_policy(self):
        self.assertEqual(p.plan([]), [])
        self.assertEqual(p.plan([dt(9,19)]), [])
        self.assertEqual(p.plan([dt(9,20)]), [dt(9)])
        self.assertEqual(p.plan([dt(10,0), dt(11,0), dt(12,0)]), [dt(9), dt(10)])
        for n, count in [(4,3), (5,2)]:
            tips = [dt(10,0)]*n + [dt(12,0)]*2 + [dt(14,0)]*2
            self.assertEqual(len(p.plan(tips)), count)
        tips = [dt(h,0) for h in [13]*6+[14]+[15]*3+[16]*2+[18]]
        self.assertEqual(p.plan(tips), [dt(12), dt(14)])

    def test_selection(self):
        self.assertEqual(self.tick()['paired'], 3)
        self.visit = Mock(wraps=self.visit)
        self.tick()
        self.visit.assert_not_called()
        self.now = dt(10)
        self.events[1]['book'] = 'missing'
        self.raw = self.raw.replace(b'60%', b'61%').replace(b'40%', b'39%')
        self.save()
        result = self.tick()
        self.assertEqual((result['changed'], result['paired'], result['observations']), (2,4,5))
        self.assertIsNone(result['latest']['2']['quote'])
        self.assertEqual(result['latest']['1']['origin'], dt(9).isoformat())
        self.now = dt(11)
        self.tick()
        self.visit.assert_called_once()
        self.assertFalse((self.root/'COOPER/imports').exists())

    def test_unchanged(self):
        self.tick()
        self.now = dt(10)
        self.save()
        result = self.tick()
        self.assertEqual(result['unchanged'], 2)
        self.assertEqual(result['latest']['2']['observed'], self.now.isoformat())
        self.assertIsNone(result['latest']['2']['changed_at'])

    def test_eligibility(self):
        self.events[0]['state'] = 'in'
        self.events[1]['status'] = 'POSTPONED'
        self.save()
        self.assertEqual(self.tick()['planned'], [dt(11).isoformat()])
        self.now = dt(11)
        self.events[2]['tip'] = dt(13).isoformat()
        self.save()
        with self.assertRaises(ValueError):
            self.tick()
        self.assertFalse(p.status(self.root, self.now)['latest'])

    def test_late_durable(self):
        clock = Mock(side_effect=[dt(9), dt(9), dt(9), dt(9), dt(10,0)])
        p.tick(self.root, clock, self.visit)
        self.assertEqual(set(p.status(self.root, dt(10,0))['latest']), {'2', '3'})

    def test_early_observer_is_optional_and_closed(self):
        page = Mock()
        page.add_init_script.side_effect = RuntimeError('private')
        self.assertIsNone(p.install_table_observer(page))
        page.add_init_script.assert_called_once()
        page.goto.assert_not_called()
        for bad in (None, 'private', {}, dict(pointerdown=1, pointerup=True, click=False)):
            frame, button, log = Mock(), Mock(), {}
            button.get_attribute.return_value = 'false'
            frame.evaluate_handle.return_value.evaluate.return_value = dict(
                seen=dict(pointerdown=True, pointerup=True, click=True), early=bad)
            p.capture.activate_table(frame, button, log, early_key='private')
            button.click.assert_called_once_with()
            self.assertTrue(log['activation']['events']['click'])
            self.assertNotIn('early_events', log['activation'])
            self.assertNotIn('private', json.dumps(log))

    def test_failed_opening_records_safe_stage_without_retry(self):
        frame = Mock()
        frame.evaluate.return_value = dict(table=False, capsules=True, rows=0, range='1–6',
                                           hidden=False, focused=True, extra='private')
        self.visit = Mock(side_effect=lambda d, log: p.collect_today(Mock(), d, log))
        with patch.object(p.capture, 'open_table', return_value=frame), patch(
                'cooper_window.ready_default', side_effect=TimeoutError('private')):
            with self.assertRaises(TimeoutError):
                self.tick()
        failure, = self.store.rglob('failure.json')
        self.assertNotIn('private', failure.read_text())
        record = json.loads(failure.read_text())
        self.assertEqual((record['stage'],record['saved']), ('initial_table',0))
        self.assertTrue(record['table_at_failure']['capsules'])
        self.assertFalse(self.tick()['latest'])
        self.visit.assert_called_once()

    def test_failure_preserves(self):
        initial = self.tick()['latest']
        self.now = dt(10)
        self.save()
        self.visit = Mock(side_effect=TimeoutError)
        with self.assertRaises(TimeoutError):
            self.tick()
        result = self.tick()
        self.assertEqual(result['latest'], initial)
        self.assertEqual(len(result['failures']), 1)
        self.visit.assert_called_once()

    def test_disabled_or_owned(self):
        self.visit = Mock()
        with (self.root/'COOPER/lock').open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.tick()
        (self.root/'recovery-3a/enabled').write_text('0')
        self.assertTrue(self.tick()['failures'])
        self.visit.assert_not_called()

    def test_wrong_sport_and_unfinished_scan(self):
        path = self.save() / 'schedule-2027-01-01.json'
        path.write_text(path.read_text().replace('/mens-', '/womens-'))
        self.assertTrue(self.tick()['failures'])
        path = self.save() / 'report.json'
        put(path, dict(p.read(path), finished=dt(9,11).isoformat()))
        self.assertFalse(self.tick()['planned'])

    def test_quotes(self):
        data = p.scan(self.root, self.now)
        first = data[2][0]
        self.assertTrue(p.quote(first, data, dt(9,21)))
        self.assertIsNone(p.quote(first, data, dt(9,22)))
        for changes in [dict(bid='0'), dict(ask='.4'), dict(match='unknown'),
                        dict(received=dt(9,11).isoformat())]:
            self.assertIsNone(p.quote(dict(first, **changes), data, self.now))
        first['candidate_home_yes'] = '2'
        self.assertIsNone(p.quote(first, data, self.now))

    def test_stale_or_partial(self):
        self.raw = self.raw.replace(b'2027-01-01', b'2026-12-31')
        with self.assertRaisesRegex(ValueError, 'stale_date'):
            self.tick()
        self.assertEqual(self.tick()['observations'], 0)

    def test_reversed_ambiguous(self):
        first, second, _ = self.events
        second.update(away=first['home'], home=first['away'])
        self.save()
        self.assertEqual(set(self.tick()['latest']), {'3'})

    def test_missing_run(self):
        first = self.tick()
        self.now = dt(10)
        with self.assertRaises(ValueError):
            self.tick()
        self.assertEqual(first['latest'], self.tick()['latest'])

    def test_interrupted_slot(self):
        self.tick()
        self.now = dt(10)
        self.save()
        (self.store/'1010').mkdir()
        self.visit = Mock()
        self.assertTrue(self.tick()['failures'])
        self.visit.assert_not_called()

    def test_invalid_evidence(self):
        self.tick()
        (self.store/'0910/validated.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.tick()

    def test_missed(self):
        self.tick()
        self.now = dt(10,11)
        self.assertEqual(self.tick()['failures'][0][1], 'missed')

    def test_bounded(self):
        self.raw = self.raw.replace(b'60%', b'&lt;1%').replace(b'40%', b'&gt;99%')
        self.assertEqual(self.tick()['observations'], 0)

    def test_controls(self):
        self.visit = Mock()
        (self.root/'COOPER-prospective/enabled').write_text('0')
        self.assertFalse(self.tick()['enabled'])
        self.visit.assert_not_called()

    def test_first_observation_vs_baseline(self):
        games = read_page(self.raw, '.mhtml')[0]['games']
        base = dict(session='morning', received=dt(8,2).isoformat(),
                    values={str(i+1): g['cells'] for i, g in enumerate(games)})
        with patch.object(p, 'baseline', return_value=base):
            result = self.tick()
        self.assertEqual((result['unchanged'], result['first'], result['events_changed']), (3,0,0))
        self.now = dt(10)
        self.save()
        self.raw = self.raw.replace(b'83', b'84')
        result = self.tick()
        self.assertEqual((result['changed'], result['probability_changed']), (2,0))

    def test_seal_crosses_tip(self):
        save = p.append
        def slow(path, data):
            save(path, data)
            if path.name == 'sealed.json':
                self.now = dt(10,0)
        with patch.object(p, 'append', slow):
            state = self.tick()
        self.assertEqual(state['attempts'][0]['omitted'], ['1'])
        self.assertEqual(state['state'], 'review')
        self.assertNotIn('1', state['latest'])

    def test_closed_game_cannot_reopen(self):
        self.tick()
        self.now = dt(9,40)
        self.events[1]['state'] = 'in'
        self.save('20270101T153500Z-' + 'b'*32)
        self.now = dt(10)
        self.events[1]['state'] = 'pre'
        self.save()
        state = self.tick()
        self.assertEqual(state['attempts'][-1]['omitted'], ['2'])
        self.assertEqual(state['latest']['2']['origin'], dt(9).isoformat())
        self.assertEqual(state['latest']['3']['origin'], dt(10).isoformat())

    def test_partial_change_visible(self):
        self.tick()
        self.now = dt(10)
        self.events[2]['tip'] = dt(14).isoformat()
        self.save()
        state = self.tick()
        self.assertEqual(state['attempts'][-1]['omitted'], ['3'])
        self.assertEqual(state['latest']['3']['origin'], dt(9).isoformat())
        self.assertEqual(state['state'], 'review')
