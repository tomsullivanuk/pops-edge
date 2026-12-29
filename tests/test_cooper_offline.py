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

    def test_injected_page_to_import(self):
        day=dt.datetime.now(c.CT).date().isoformat()
        source=fake(4).decode().replace('2026-12-22',day)
        message='Content-Type: text/html; charset=utf-8\r\n\r\n'+source
        frame=Mock()
        control=Mock()
        control.count.return_value=1
        control.input_value.return_value=day
        control.evaluate.return_value=day
        control.evaluate_all.return_value=[day]
        control.locator.return_value=control
        absent=Mock()
        absent.count.return_value=0
        frame.locator.side_effect=lambda selector: absent if 'pager' in selector else control
        frame.evaluate.return_value=[day,'',None,source,[[f'A{i}',f'B{i}'] for i in range(1,5)]]
        page=Mock(url=c.URL)
        page.context.new_cdp_session.return_value.send.return_value={'data':message}
        with TemporaryDirectory() as tmp, patch.object(c,'choose',return_value=frame):
            root=Path(tmp)/'co'
            inbox_dir=Path(tmp)/'inbox'
            root.mkdir()
            inbox_dir.mkdir()
            result=c.daily(page,root,inbox_dir,day)
            self.assertEqual(result['pagination'],'single_short_table')
            self.assertEqual(result['games'],4)
            session=inbox_dir/result['session']
            report=inbox.scan(session,root/'imports')
            self.assertEqual(report['status'],'ranges_complete',report['issues'])
            self.assertEqual(report['unique_games'],4)
            self.assertEqual(json.loads((session/'manifest.json').read_bytes()),json.loads(json.dumps(result)))
            page.goto.assert_not_called()

    def test_short(self):
        for n in (1, 9, 10, 24, 25):
            b=fake(n)
            self.assertEqual(parse(b)['short'], n < 25)
            for broken in (b.split(b'<footer')[0], b+b'<button>Next</button>', b.replace(b'ct-more', b'ct-pager')):
                try:
                    self.assertFalse(parse(broken)['short'])
                except ValueError as exc:
                    self.assertEqual(str(exc), 'bad_range')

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

    def run_capture(self):
        with patch.object(c,'state',side_effect=[self.first,self.first,self.last,self.last,self.last]), patch.object(
                c,'choose',return_value=self.frame), patch.object(c,'verify'):
            return c.capture(self.page,'2026-12-29',self.folder,self.log,self.frame)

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
