"""Run with disposable network-denied Chromium and the dedicated phone dependencies."""
import time
from tests.test_phone_viewer import Origin, fixture
from phone_export import project


def exercise(browser):
    Origin.setUpClass()
    case = Origin()
    case.setUp()
    try:
        token = case.sign()
        for width, height in ((320, 568), (390, 844), (430, 932), (844, 390)):
            ctx = browser.new_context(viewport={'width':width, 'height':height},
                                      is_mobile=True, has_touch=True,
                                      offline=True, service_workers='block')
            def serve(route):
                if route.request.url != 'https://summary.example.org/':
                    return route.abort()
                code, body = case.request(token)
                route.fulfill(status=code, content_type='text/html', body=body)
            ctx.route('**/*', serve)
            page = ctx.new_page()
            now = int(time.time())
            for age in (0, 310, 3700):
                case.save('snapshot', project(fixture(now-age), now-age))
                response = page.goto('https://summary.example.org/')
                assert response.status == (503 if age == 3700 else 200)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                assert not page.locator('a,button,form,input,script,img,iframe').count()
                if age < 3600:
                    assert page.locator('time').count() == 9
                    assert page.get_by_text('Stale snapshot').count() == int(age == 310)
                else:
                    assert page.get_by_text('Saved summary unavailable.').count() == 1
            ctx.close()
            print('PASS', width, height)
    finally:
        case.doCleanups()
