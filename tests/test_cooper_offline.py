"""Synthetic checks only. No provider, installed profile or network."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import plistlib
from cooper_capture import choose
from cooper_inbox import scan

from tests.test_cooper_archive import table

import unittest
from unittest.mock import Mock, patch
import json
import datetime as dt
import cooper_inbox as inbox
import cooper_capture as c
import cooper_retry as retry
import cooper_watch as watch
import cooper_window as window

class Frame:
    def __init__(self,show):
        self.show=show
        self.parent_frame=SimpleNamespace(parent_frame=None)
    def locator(self,*a):
        return self
    def get_by_role(self,*a,**kw):
        return self
    def count(self):
        return 1
    def inner_text(self):
        return 'Upcoming games'
    def is_visible(self):
        return True
    def frame_element(self):
        return SimpleNamespace(is_visible=lambda:self.show,evaluate=lambda js:True)

def fake(n):
    raw=table(1,n)['WebMainResource']['WebResourceData'].split(b'</table>')[0]
    return raw.replace(b'<table>',b'<div><div><table class="ct-t"><tbody>')+b'</tbody></table></div><div class="ct-more"></div></div><footer class="sb-chart-credit"></footer>'
def parse(b):
    return inbox.read_page(plistlib.dumps(dict(WebMainResource=dict(WebResourceData=b))),'.webarchive')[0]

class Offline(unittest.TestCase):
    def test_activation_observation_never_reclicks_or_changes_errors(self):
        for pressed in ('true', 'false'):
            button, frame, log = Mock(), Mock(), {}
            button.get_attribute.return_value = pressed
            frame.evaluate_handle.side_effect = RuntimeError('lost probe')
            frame.evaluate.side_effect = RuntimeError('lost sample')
            c.activate_table(frame, button, log)
            self.assertEqual(button.click.call_count, int(pressed == 'false'))
            self.assertIsNone(log['activation']['after'])
        button.click.side_effect = TimeoutError('original')
        with self.assertRaisesRegex(TimeoutError, 'original'):
            c.activate_table(frame, button, log)
        self.assertEqual(button.click.call_count, 2)

    def test_table_sample_has_closed_fields(self):
        frame = Mock()
        frame.evaluate.return_value = dict(table='private', capsules=True, rows=0,
                                            date='private', range='private', text='private')
        self.assertEqual(c.table_sample(frame), dict(table=None, capsules=True, rows=0,
                         hidden=None, focused=None, date=None, range=None))

    def test_frames_and_imports(self):
        a,b=Frame(False),Frame(True)
        page=SimpleNamespace(frames=[a,b])
        assert choose(page) is b
        a.show=True
        try:
            choose(page)
            raise AssertionError('ambiguous frames accepted')
        except ValueError as exc:
            assert str(exc)=='multiple_visible_games_frames'
        a.show=b.show=False
        assert choose(page) is None
        with TemporaryDirectory() as td:
            folder=Path(td)/'2026-12-22'
            store=Path(td)/'out'
            folder.mkdir()
            def run():
                return scan(folder,store)
            assert run()['status']=='empty'
            one=table(1,25)
            for n in [76,26,51]:
                (folder/f'{n}.webarchive').write_bytes(plistlib.dumps(dict(
                    WebMainResource=dict(WebResourceData=b''),WebSubframeArchives=[one,table(n,min(86,n+24),n==76)])))
            assert run()['missing']==[[1,25]]
            p=folder/'first.webarchive'
            p.write_bytes(plistlib.dumps(one))
            r=run()
            assert r['unique_games']==86 and r['status']=='ranges_complete',r['issues']
            p.rename(folder/'rename.webarchive')
            assert run()['receipts']==r['receipts']
            (folder/'extra.webarchive').write_bytes(plistlib.dumps(table(1,24)))
            assert 'conflicting_page_1' in run()['issues']
            (folder/'symlink.webarchive').symlink_to(folder/'rename.webarchive')
            assert ['symlink.webarchive','unsafe_file_or_size'] in run()['issues']
            (folder/'manifest.json').write_text('{}')
            assert 'manifest_unverified' in run()['issues']

    def _single_to_import(self,n,*,empty_markers=1,pager=False,truncated=False):
        day=dt.datetime.now(c.CT).date().isoformat()
        source=fake(n).decode().replace('2026-12-22',day)
        archived=source.split('<footer')[0] if truncated else source
        message='Content-Type: text/html; charset=utf-8\r\n\r\n'+archived
        frame=Mock()
        control=Mock()
        control.count.return_value=1
        control.input_value.return_value=day
        control.evaluate.return_value=day
        control.evaluate_all.return_value=[day]
        control.locator.return_value=control
        marker=Mock()
        marker.count.return_value=empty_markers
        controls=Mock()
        controls.count.return_value=int(pager)
        frame.locator.side_effect=lambda selector: (controls if 'pager' in selector else
                                                    marker if 'ct-more' in selector else control)
        frame.evaluate.return_value=[day,'',None,source,[[f'A{i}',f'B{i}'] for i in range(1,n+1)]]
        page=Mock(url=c.URL)
        page.context.new_cdp_session.return_value.send.return_value={'data':message}
        with TemporaryDirectory() as tmp, patch.object(c,'choose',return_value=frame):
            root=Path(tmp)/'co'
            inbox_dir=Path(tmp)/'inbox'
            root.mkdir()
            inbox_dir.mkdir()
            result=c.daily(page,root,inbox_dir,day)
            self.assertEqual(result['games'],n)
            session=inbox_dir/result['session']
            report=inbox.scan(session,root/'imports')
            self.assertEqual(report['unique_games'],n)
            self.assertEqual(json.loads((session/'manifest.json').read_bytes()),json.loads(json.dumps(result)))
            page.goto.assert_not_called()
            return result,report

    def test_injected_page_to_import(self):
        for n in (4,24,25):
            with self.subTest(rows=n):
                result,report=self._single_to_import(n)
                self.assertEqual(result['status'],'saved_locally')
                self.assertEqual(result['pagination'],'single_short_table')
                page,=result['pages']
                self.assertEqual(page['positions'],f'1–{n}')
                self.assertIs(page['terminal'],True)
                self.assertEqual(report['status'],'ranges_complete',report['issues'])

    def test_full_page_requires_live_confirmation_even_with_complete_archive(self):
        for markers,pager in ((0,False),(2,False),(1,True)):
            with self.subTest(markers=markers,pager=pager):
                result,report=self._single_to_import(25,empty_markers=markers,pager=pager)
                self.assertEqual(result['status'],'review_unconfirmed')
                self.assertEqual(result['warning'],'terminal_unconfirmed')
                self.assertIsNone(result['pages'][0]['terminal'])
                self.assertEqual(report['status'],'review')
                self.assertIn('manifest_unverified',report['issues'])
        # Legacy manifests for strictly smaller short tables retain their existing treatment.
        result,report=self._single_to_import(24,empty_markers=0)
        self.assertEqual(result['status'],'review_unconfirmed')
        self.assertEqual(report['status'],'ranges_complete',report['issues'])

    def test_short(self):
        for n in (1, 9, 10, 24, 25):
            b=fake(n)
            self.assertTrue(parse(b)['short'])
            for broken in (b.split(b'<footer')[0], b+b'<button>Next</button>', b.replace(b'ct-more', b'ct-pager')):
                try:
                    self.assertFalse(parse(broken)['short'])
                except ValueError as exc:
                    self.assertEqual(str(exc), 'bad_range')

    def test_full_page_without_complete_terminal_layout(self):
        result,report=self._single_to_import(25,truncated=True)
        self.assertEqual(result['status'],'review_unconfirmed')
        self.assertEqual(report['status'],'review')
        b=fake(25)
        for broken in (b.split(b'></footer>')[0], b.split(b'</footer>')[0],
                       b.replace(b'</tbody>',b'<tr></tr></tbody>'),
                       b.replace(b'ct-more">',b'ct-more">Loading'),
                       b+b'<button>Previous</button>', b+b'<span class="ct-page-range"></span>'):
            with self.subTest(tail=broken[-130:]):
                page=parse(broken)
                self.assertFalse(page['short'])
                self.assertIsNone(page['terminal'])
        with self.assertRaisesRegex(ValueError,'bad_table'):
            parse(fake(26))

    def test_full_first_page_needs_the_rest_of_the_slate(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)/'2026-12-22'
            store=Path(tmp)/'imports'
            folder.mkdir()
            (folder/'first.webarchive').write_bytes(plistlib.dumps(table(1,25)))
            partial=scan(folder,store)
            self.assertIs(partial['pages'][0]['terminal'],False)
            self.assertEqual(partial['status'],'review')
            self.assertIn('terminal_unconfirmed_or_inconsistent',partial['issues'])
            (folder/'last.webarchive').write_bytes(plistlib.dumps(table(26,26,True)))
            complete=scan(folder,store)
            self.assertEqual(complete['status'],'ranges_complete',complete['issues'])
            self.assertEqual(complete['unique_games'],26)

    def test_daily_failure(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)/'root'
            root.mkdir()
            day=dt.datetime.now(c.CT).date().isoformat()
            page=SimpleNamespace(url=c.URL)
            with patch('cooper_window.collect', side_effect=ValueError('day_unavailable')):
                with self.assertRaises(ValueError):
                    c.daily(page,root,Path(tmp)/'inbox',day)
            p=root/'attempts'/day/'result.json'
            b=p.read_bytes()
            self.assertEqual(json.loads(b)['status'],'needs_review')
            with self.assertRaises(FileExistsError):
                c.daily(page,root,Path(tmp)/'inbox',day)
            self.assertEqual(p.read_bytes(),b)
            with self.assertRaises(ValueError):
                c.daily(page,root,Path(tmp)/'inbox',day,retry=1)

    def test_retry_limits(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)/'co'
            root.mkdir()
            now=dt.datetime(2026,12,24,8,30,tzinfo=c.CT)
            old=dict(status='needs_review',day='2026-12-24',reason='TimeoutError',
                     diagnostic=dict(reason='TimeoutError',outcome='failed',stage='page_range'))
            self.assertIsNone(retry.retry_kind(old,root,now))
            for path in (root/'enabled',root/'browser-recovery',root.parent/'recovery-3a/enabled'):
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b'1')
            self.assertEqual(retry.retry_kind(old,root,now),'browser')
            self.assertIsNone(retry.retry_kind(old,root,now.replace(hour=9)))
            self.assertIsNone(retry.retry_kind(dict(old,session='completed'),root,now))

    def test_poll_separate(self):
        with TemporaryDirectory() as tmp:
            src=Path(tmp)/'src'
            store=Path(tmp)/'store'
            day='2026-12-22'
            (src/day).mkdir(parents=True)
            with self.assertRaises(ValueError):
                watch.poll(src,src/'out')
            (src/day/'one.webarchive').write_bytes(plistlib.dumps(table(1,25,True)))
            self.assertEqual(watch.poll(src,store)[day]['games'],25)
            with patch.object(watch,'scan',side_effect=AssertionError):
                self.assertEqual(watch.poll(src,store)[day]['status'],'ranges_complete')
            self.assertEqual(list(src.iterdir()),[src/day])

    def test_retry_targets(self):
        failure = dict(error='TimeoutError', diagnostic=dict(reason='TimeoutError',
                       outcome='failed', stage='first_row'))
        data = dict(day='2026-12-22', finished='2026-12-22T08:00:00-06:00',
                    available_dates=['2026-12-23','2026-12-24'],
                    future={'2026-12-23':failure,'2026-12-24':dict(error='probability_total')})
        now = dt.datetime.fromisoformat(data['finished'])
        self.assertFalse(retry.pending(data,now,1))
        self.assertEqual(retry.pending(data,now+dt.timedelta(minutes=10),1),{'2026-12-23'})
        self.assertFalse(retry.pending(dict(data,retry=1),now+dt.timedelta(minutes=10),2))
        self.assertFalse(retry.pending(dict(data,window_error='invalid_date_menu'),now+dt.timedelta(minutes=10),1))

    def test_advance_chain(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'lock').touch()
            day='2026-12-22'
            base=root/'attempts'/day
            base.mkdir(parents=True)
            target='2026-12-23'
            failure=dict(error='TimeoutError', diagnostic=dict(reason='TimeoutError',
                         outcome='failed', stage='first_row'))
            original=dict(day=day, finished='2026-12-22T08:00:00-06:00',
                          available_dates=[target], future={target:failure})
            c.record(base/'result.json',original)
            at=dt.datetime.fromisoformat('2026-12-22T08:20:00-06:00')
            def fixture(page,day,folder,m,only):
                path=folder/'future'/target
                path.mkdir(parents=True)
                c.record(path/'snapshot.json',dict(games=4))
                m['future']={target:dict(games=4,sha256=retry.sha(retry.raw(path/'snapshot.json')))}
            with patch.object(retry,'active',return_value=True), patch.object(retry,'dt',wraps=dt) as clock, patch(
                    'cooper_window.collect',side_effect=fixture):
                clock.datetime.now.return_value=at
                clock.datetime.fromisoformat.side_effect=dt.datetime.fromisoformat
                page=SimpleNamespace(url=c.URL)
                retry.advance_retry(root,base,base,day,{target},1,page=page)
            self.assertEqual(retry.advances(root,base,base,original,at)['future'][target]['games'],4)
            self.assertEqual(retry.read(base/'result.json'),original)
            c.record(base/'advance1'/'future'/target/'snapshot.json',dict(games=5))
            with self.assertRaises(ValueError):
                retry.advances(root,base,base,original,at)

class Transitions(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)
        self.page=Mock()
        self.frame=Mock()
        self.date=Mock()
        self.date.input_value.return_value='2026-12-27'
        self.date.locator.return_value.count.return_value=1
        self.date.evaluate.return_value='2026-12-27'
        self.conference=Mock()
        self.conference.input_value.return_value=''
        self.other=Mock()
        self.other.count.return_value=1
        self.other.evaluate_all.return_value=['old','pair']
        self.frame.locator.side_effect=lambda x: self.date if 'Date' in x else (
            self.conference if 'Conference' in x else self.other)
        self.log=dict(pages=[])
        self.first=('1–25',[['score']]*25,[[str(i),'B'] for i in range(25)],False)
        self.last=('26–26',[['score']],[['25','B']],True)
        self.page.context.new_cdp_session.return_value.send.return_value={'data':'fixture'}

        self.probe=self.frame.evaluate_handle.return_value
        self.returned=dict(clicks=1,missed=False)
        self.recoveries=0
        self.probe.evaluate.side_effect=self.evaluate
        self.ranges=self.other.filter.return_value.wait_for

    def evaluate(self, js):
        if 'recover()' in js:
            self.recoveries+=1
            return True
        if 'sample()' in js:
            values=dict(date='2026-12-29',conference_clear=True,range=self.first[0],ids=self.first[2],
                        enabled=True,clicks=0,missed=False)
            if self.other.get_by_role.return_value.click.called:
                values.update(self.returned)
                if self.recoveries:
                    values.update(clicks=1,missed=False)
                if self.ranges.call_count==2 and not self.ranges.side_effect:
                    values.update(range=self.last[0],ids=self.last[2],enabled=False)
            return values

    def run_capture(self, signatures=None, replay_view=None):
        views = [self.first, self.first]
        if self.returned.get('missed'):
            views.append(replay_view or self.first)
        views.extend([self.last] * 3)
        with patch.object(c,'state',side_effect=views), patch.object(
                c,'choose',return_value=self.frame), patch.object(c,'verify'):
            return c.capture(self.page,'2026-12-29',self.folder,self.log,self.frame,signatures)

    def test_changed_date_and_second_page(self):
        self.assertEqual(self.run_capture(),26)
        self.date.select_option.assert_called_once_with('2026-12-29')
        self.conference.select_option.assert_not_called()
        calls=self.frame.wait_for_function.call_args_list
        self.assertEqual([x.kwargs['arg'] for x in calls],[['old','pair'],sum(self.first[2],[])])
        self.other.get_by_role.return_value.click.assert_called_once()

    def test_stale_date_no_save(self):
        self.frame.wait_for_function.side_effect=TimeoutError
        with self.assertRaises(TimeoutError):
            self.run_capture()
        self.assertFalse(self.log['pages'])

    def test_partial_old_table(self):
        self.other.evaluate_all.return_value=['B','1','old','pair']
        with self.assertRaisesRegex(ValueError,'unchanged_table'):
            self.run_capture()
        self.assertFalse(self.log['pages'])

    def test_stale_second_page(self):
        self.date.input_value.return_value='2026-12-29'
        self.frame.wait_for_function.side_effect=TimeoutError
        with self.assertRaises(TimeoutError):
            self.run_capture()
        self.date.select_option.assert_not_called()
        self.other.get_by_role.return_value.click.assert_called_once()
        self.assertEqual(len(self.log['pages']),1)

    def test_optional_transition_fields_only_accept_booleans(self):
        self.returned.update(hidden='private', focused=1, anyDown=['private'], anyUp=False)
        self.assertEqual(self.run_capture(), 26)
        trace, = self.log['diagnostic']['transitions']
        self.assertNotIn('private', json.dumps(trace))
        for key in ('hidden', 'focused', 'anyDown'):
            self.assertIsNone(trace['returned'][key])
        self.assertIs(trace['returned']['anyUp'], False)
        self.other.get_by_role.return_value.click.assert_called_once()

    def test_missed_click_one_recovery(self):
        self.returned=dict(clicks=0,missed=True)
        self.assertEqual(self.run_capture(),26)
        self.assertEqual(self.recoveries,1)
        self.other.get_by_role.return_value.click.assert_called_once()
        trace,=self.log['diagnostic']['transitions']
        self.assertTrue(trace['activated'])
        self.assertEqual(trace['before']['ids_sha256'],trace['returned']['ids_sha256'])
        self.assertNotEqual(trace['before']['ids_sha256'],trace['settled']['ids_sha256'])
        self.assertEqual(trace['settled']['range'],'26–26')
        self.assertNotIn('ids',trace['before'])
        self.assertEqual([p['positions'] for p in self.log['pages']],['1–25','26–26'])

    def test_delayed_and_split_updates_do_not_reclick(self):
        self.returned.update(range=self.last[0])  # Range already changed, IDs still old.
        self.assertEqual(self.run_capture(),26)
        self.assertEqual(self.recoveries,0)
        self.other.get_by_role.return_value.click.assert_called_once()
        self.probe.dispose.assert_called_once()

    def test_stall_preserves_retry_stage_and_original_page(self):
        self.ranges.side_effect=[None,TimeoutError]
        with self.assertRaises(TimeoutError):
            self.run_capture()
        c.finish_trace(self.log,'failed','TimeoutError')
        d=self.log['diagnostic']
        self.assertTrue(retry.timeout(d))
        self.assertEqual((d['stage'],d['page']),('page_range',2))
        self.assertEqual(d['transitions'][0]['failure']['range'],'1–25')
        self.assertEqual(self.recoveries,0)
        self.assertEqual(len(self.log['pages']),1)
        self.assertFalse((self.folder/'COOPER-2026-12-29-02.mhtml').exists())

    def test_unobserved_click_is_not_evidence_of_a_miss(self):
        self.returned=dict(clicks=0,missed=False)
        self.ranges.side_effect=[None,TimeoutError]
        with self.assertRaises(TimeoutError):
            self.run_capture()
        self.assertEqual(self.recoveries,0)

    def test_failed_recovery_uses_one_deadline(self):
        self.returned=dict(clicks=0,missed=True)
        self.ranges.side_effect=[None,TimeoutError]
        def clock():
            return 25 if self.other.get_by_role.return_value.click.called else 0
        with patch.object(c.time,'monotonic',side_effect=clock):
            with self.assertRaises(TimeoutError):
                self.run_capture()
        self.assertEqual(self.recoveries,1)
        self.assertLessEqual(self.ranges.call_args.kwargs['timeout'],6000)
        self.assertEqual(len(self.log['pages']),1)

    def test_wrong_date_blocks_recovery(self):
        self.returned=dict(date='2027-01-02',missed=True,clicks=0)
        with self.assertRaisesRegex(ValueError,'wrong_date_filter_or_pager'):
            self.run_capture()
        self.assertEqual(self.recoveries,0)
        self.assertEqual(len(self.log['pages']),1)

    def test_changed_conference_blocks_recovery(self):
        self.returned=dict(conference_clear=False,missed=True,clicks=0)
        with self.assertRaisesRegex(ValueError,'wrong_date_filter_or_pager'):
            self.run_capture()
        self.assertEqual(self.recoveries,0)
        self.assertEqual(len(self.log['pages']),1)

    def test_double_click_cannot_authorize_a_snapshot(self):
        self.returned=dict(clicks=2,missed=False)
        with self.assertRaisesRegex(ValueError,'wrong_date_filter_or_pager'):
            self.run_capture()
        self.assertEqual(self.recoveries,0)
        self.page.context.new_cdp_session.return_value.send.assert_called_once()

    def test_stale_frame_no_reactivation(self):
        self.returned=dict(missed=True,clicks=0)
        def active(page):
            return Mock() if self.other.get_by_role.return_value.click.called else self.frame
        with patch.object(c,'choose',side_effect=active):
            with self.assertRaisesRegex(ValueError,'active_frame_changed'):
                c._advance(self.page,self.frame,dict(day='2026-12-29'),2,26,self.first)
        self.assertEqual(self.recoveries,0)

    def test_skip_fails_without_second_snapshot(self):
        self.last=('51–51',*self.last[1:])
        with self.assertRaisesRegex(ValueError,'page_gap_or_size'):
            self.run_capture()
        self.page.context.new_cdp_session.return_value.send.assert_called_once()

    def test_reversed_duplicate_after_recovery(self):
        self.returned=dict(missed=True,clicks=0)
        self.last[2][0]=['B','1']
        with self.assertRaisesRegex(ValueError,'overlap'):
            self.run_capture()
        self.assertEqual(len(self.log['pages']),1)

    def test_prior_dates_page_cannot_be_reused(self):
        self.date.input_value.return_value='2026-12-29'
        signatures={}
        self.assertEqual(self.run_capture(signatures),26)
        self.assertEqual(len(signatures),2)
        for key in signatures:
            signatures[key]='2027-01-02'
        self.first[1][0]=['changed score']
        self.first[2].reverse()
        self.log=dict(pages=[])
        with self.assertRaisesRegex(ValueError,'unchanged_table'):
            self.run_capture(signatures)
        self.assertFalse(self.log['pages'])

    def test_unsaved_default_can_return_on_second_page(self):
        self.other.evaluate_all.return_value=['B','25']
        with self.assertRaisesRegex(ValueError, 'unchanged_table'):
            self.run_capture({})
        self.page.context.new_cdp_session.return_value.send.assert_called_once()
        self.assertEqual(len(self.log['pages']),1)

    def test_partly_repainted_page_from_preceding_date(self):
        prior = {frozenset({('25','B'),('26','C')}):'2026-12-27'}
        self.last=('26–27',[['score']]*2,[['25','B'],['fresh','pair']],True)
        with self.assertRaisesRegex(ValueError,'unchanged_table'):
            self.run_capture(prior)
        self.assertEqual(len(self.log['pages']),1)

    def test_same_ids_with_changed_forecasts_veto_recovery(self):
        self.returned=dict(missed=True,clicks=0)
        changed=(self.first[0],[['changed']]*25,*self.first[2:])
        with self.assertRaisesRegex(ValueError,'changed_during_save'):
            self.run_capture(replay_view=changed)
        self.assertEqual(self.recoveries,0)
        self.assertEqual(len(self.log['pages']),1)

    def test_frame_inspection_timeout_is_not_a_click_timeout(self):
        def inspect(page):
            if self.other.get_by_role.return_value.click.called:
                raise TimeoutError
            return self.frame
        log = dict(day='2026-12-29')
        with patch.object(c,'choose',side_effect=inspect), self.assertRaises(TimeoutError):
            c._advance(self.page,self.frame,log,2,26,self.first)
        c.finish_trace(log,'failed','TimeoutError')
        self.assertEqual(log['diagnostic']['stage'],'active_frame')
        self.assertFalse(retry.timeout(log['diagnostic']))

    def test_click_timeout_survives_failed_inspection(self):
        self.other.get_by_role.return_value.click.side_effect=TimeoutError
        log = dict(day='2026-12-29')
        with patch.object(c,'choose',side_effect=[self.frame,ValueError]), self.assertRaises(TimeoutError):
            c._advance(self.page,self.frame,log,2,26,self.first)
        c.finish_trace(log,'failed','TimeoutError')
        self.assertEqual(log['diagnostic']['stage'],'next_page')
        self.assertTrue(retry.timeout(log['diagnostic']))

    def test_failure_does_not_log_arbitrary_control_text(self):
        self.frame.evaluate.return_value=dict(date='private text',range='private text',rows=25)
        with patch.object(c,'choose',return_value=self.frame):
            window.failure_state(self.page,self.log)
        self.assertEqual(self.log['at_failure'],dict(date=None,range=None,rows=25))

    def test_future_failure_reports_active_frame_and_preserves_trace(self):
        today=dt.datetime.now(c.CT).date()
        tomorrow=(today+dt.timedelta(days=1)).isoformat()
        self.log['day']=today.isoformat()
        self.frame.evaluate.return_value=dict(date=tomorrow,rows=25,range='1–25')
        def fail(page,day,target,m,frame,signatures):
            c.mark(m,'page_range',2)
            m['diagnostic']['transitions']=[dict(page=2)]
            raise TimeoutError
        with patch.object(c,'open_table',return_value=self.frame), patch.object(
                window,'dates',return_value=[tomorrow]), patch.object(
                c,'choose',return_value=self.frame), patch.object(c,'capture',side_effect=fail):
            window.collect(self.page,today.isoformat(),self.folder,self.log,only={tomorrow})
        entry=self.log['future'][tomorrow]
        self.assertEqual(entry['at_failure']['date'],tomorrow)
        self.assertEqual(entry['diagnostic']['transitions'],[dict(page=2)])
        self.assertTrue(retry.timeout(entry['diagnostic']))
        self.frame.evaluate.assert_called_once()


class AdvanceReadiness(unittest.TestCase):
    def setUp(self):
        self.page, self.frame = Mock(), Mock()
        self.result = self.frame.wait_for_function.return_value
        self.result.json_value.return_value = [['B','A']]
        self.today = dt.datetime.now(c.CT).date()
        self.days = [(self.today+dt.timedelta(days=i)).isoformat() for i in range(3)]

    def test_wait_once_before_date_change_and_keep_prior_identity(self):
        with patch.object(c, 'choose', return_value=self.frame):
            self.assertEqual(window.ready_default(self.page, self.frame, self.days[0]),
                             frozenset({('A','B')}))
        self.assertEqual(self.frame.wait_for_function.call_args.kwargs['timeout'], 8000)
        self.frame.evaluate_handle.return_value.dispose.assert_called_once()
        self.result.dispose.assert_called_once()

    def test_replaced_frame_and_reversed_pair_block_selection(self):
        with patch.object(c, 'choose', side_effect=[self.frame, Mock()]):
            with self.assertRaisesRegex(ValueError, 'active_frame_changed'):
                window.ready_default(self.page, self.frame, self.days[0])
        self.result.json_value.return_value = [['B','A'],['A','B']]
        with patch.object(c, 'choose', return_value=self.frame):
            with self.assertRaisesRegex(ValueError, 'overlap'):
                window.ready_default(self.page, self.frame, self.days[0])

    def test_timeout_shared_by_targets_without_new_retry_or_snapshot(self):
        from cooper_archive import advance_reason
        self.frame.wait_for_function.side_effect = TimeoutError
        self.frame.evaluate.return_value = dict(date=self.days[0], rows=0, range='1–6')
        log = dict(day=self.days[0])
        with TemporaryDirectory() as tmp, patch.object(c,'open_table',return_value=self.frame), \
                patch.object(window,'dates',return_value=self.days), \
                patch.object(c,'choose',return_value=self.frame), patch.object(c,'capture') as capture:
            window.collect(self.page,self.days[0],Path(tmp),log,only=set(self.days[1:]))
            capture.assert_not_called()
            self.frame.wait_for_function.assert_called_once()
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual(set(log['future']),set(self.days[1:]))
        for entry in log['future'].values():
            self.assertEqual(advance_reason(entry),'Capture timed out · initial table')
            self.assertFalse(retry.timeout(entry['diagnostic']))
            self.assertEqual(entry['at_failure']['rows'],0)

    def test_targeted_visit_rejects_one_reversed_opening_pair_on_later_date(self):
        today, first, second = self.days
        log = dict(day=today)
        def rows(folder, m, stage, **options):
            stage('archive_validation', 1)
            pair = ('X','Y') if m['day']==first else ('B','A')
            return [dict(teams=[[side, tid, tid] for side, tid in zip(('away','home'), pair)])]
        with TemporaryDirectory() as tmp, patch.object(c,'open_table',return_value=self.frame), \
                patch.object(window,'dates',return_value=self.days), \
                patch.object(c,'choose',return_value=self.frame), patch.object(c,'capture',return_value=1), \
                patch.object(window,'extract',side_effect=rows):
            window.collect(self.page,today,Path(tmp),log,only={first,second})
            self.assertEqual(log['future'][first]['games'],1)
            self.assertTrue((Path(tmp)/'future'/first/'snapshot.json').exists())
            self.assertEqual(log['future'][second]['error'],'unchanged_table')
            self.assertFalse((Path(tmp)/'future'/second/'snapshot.json').exists())
