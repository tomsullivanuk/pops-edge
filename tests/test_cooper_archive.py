import plistlib
import unittest
from cooper_archive import advance_pair, read_page
from ncaa_aliases import Registry


def table(first,last,end=False):
    html='<select aria-label="Date"><option selected value="2026-12-22"></option></select>'
    html+='<select aria-label="Conference"><option selected value=""></option></select><table>'
    for i in range(first,last+1):
        html+='<tr>'
        for k,v in zip('away away_pts away_p_win home home_pts home_p_win line total'.split(),
                       ['A','83','60%','B','80','40%','A −3','163']):
            if k in ['home','away']:
                v=f'<span data-tid="{v}{i}" title="{v}">{v}</span>'
            html+=f'<td data-col="{k}">{v}</td>'
        html+='</tr>'
    html+=f'</table><span class="ct-page-range">{first}–{last}</span>'
    html+=('<button disabled>' if end else '<button>')+'Next</button>'
    return dict(WebMainResource=dict(WebResourceData=html.encode()))

class ArchiveTests(unittest.TestCase):
    def test_invalid_pair_isolated_only_for_preview(self):
        page = table(1, 2, True)
        main = page['WebMainResource']
        main['WebResourceData'] = main['WebResourceData'].replace(b'60%', b'90%', 1)
        raw = plistlib.dumps(page)
        with self.assertRaises(ValueError):
            read_page(raw, '.webarchive')
        parsed, _ = read_page(raw, '.webarchive', advance=True, isolate=True)
        self.assertEqual([x['precision'] for x in parsed['games']], ['withheld','displayed'])

    def test_bounds_and_pagination(self):
        advance_pair(['<1%', '>99%'], 1)
        with self.assertRaises(ValueError):
            advance_pair(['<1%', '<99%'], 1)
        with self.assertRaises(ValueError):
            read_page(plistlib.dumps(table(1,26,True)), '.webarchive')

    def test_identity_conflict(self):
        header = 'espn_id,program_id,location,display_name,division,conference,kalshi_label,kalshi_suffix,example_ticker'
        rows = [f'{i},MBB-{i:04},City{i},Team{i},D1,C,,,' for i in range(365)]
        raw = chr(10).join([header]+rows).encode()
        registry = Registry(raw)
        self.assertEqual(registry.identify(dict(id='0',location='City0',name='Team0')), 'D1')
        self.assertEqual(registry.identify(dict(id='0',location='City1',name='Team0')), 'conflict')
        with self.assertRaises(ValueError):
            Registry(raw+chr(10).encode()+rows[0].encode())
