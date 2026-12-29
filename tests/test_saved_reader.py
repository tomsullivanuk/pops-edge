import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

import saved_reader as web


class ReaderFixture(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.paths = {k: str(self.base/k) for k in ('root', 'mlb', 'state', 'comparisons', 'inbox')}
        for path in self.paths.values():
            Path(path).mkdir()
        (self.base/'root/Data/NFL').mkdir(parents=True)
        self.file = self.base/'config.json'
        self.file.write_text(json.dumps(dict(self.paths, port=0)))
        self.config = web.Config.load(self.file)

    def start(self, actions=None, **options):
        http = (web.server(self.config, **options) if actions is None else
                ThreadingHTTPServer((web.HOST, 0), web.make_handler(self.config, actions=actions)))
        self.assertEqual(http.server_address[0], '127.0.0.1')
        self.addCleanup(http.server_close)
        thread = threading.Thread(target=http.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        self.port = http.server_port
        self.host = '127.0.0.1:' + str(self.port)
        self.headers = [('Host', self.host)]
        status, body = self.request('/')
        self.assertEqual(status, 200)
        self.html = body
        token = re.search(rb"const token='([a-f0-9]{64})'", body)[1].decode()
        self.auth = self.headers + [('Origin', 'http://' + self.host), ('X-Pops-Token', token),
                                    ('Content-Type', 'application/json')]
        return http.RequestHandlerClass.workflow

    def request(self, path, body=None, headers=None, method=None):
        conn = http.client.HTTPConnection(web.HOST, self.port, timeout=5)
        try:
            conn.putrequest(method or ('GET' if body is None else 'POST'), path, skip_host=True)
            for key, value in self.headers if headers is None else headers:
                conn.putheader(key, value)
            if body is not None:
                conn.putheader('Content-Length', str(len(body)))
            conn.endheaders(body)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()


class PortableReader(ReaderFixture):
    def test_navigation_does_not_dispatch(self):
        before = set(self.base.rglob('*'))
        with patch('nfl_refresh.Workflow.prepare_inputs', side_effect=AssertionError), patch(
                'nfl_refresh.kalshi.capture', side_effect=AssertionError):
            self.start()
            self.assertIn(b": await api('/api/state')", self.html)
            for route, expected in [('/api/state', 200), ('/predictions/nfl', 303),
                                    ('/performance/nfl', 200), ('/navigation-state.js', 200),
                                    ('/unavailable', 404)]:
                self.assertEqual(self.request(route)[0], expected)
            for route in ['/api/mlb/refresh', '/api/operations/recovery', '/api/mlb/performance/update']:
                self.assertEqual(self.request(route, b'{}', self.auth)[0], 405)
        self.assertEqual(before, set(self.base.rglob('*')))

    def test_config_closed(self):
        for changes in [dict(port=True), dict(port=65536), dict(host='0.0.0.0'),
                        dict(root='.'), dict(mlb=self.paths['inbox']), dict(state=str(self.base/'absent'))]:
            self.file.write_text(json.dumps({**self.paths, 'port': 0, **changes}))
            with self.assertRaises(ValueError):
                web.Config.load(self.file)
        self.assertFalse((self.base/'absent').exists())

    def test_authorization_and_framing(self):
        action = Mock(return_value={'ok': True})
        path = '/api/generate'
        self.start({path: action})
        self.assertEqual(self.request('/', headers=[('Host', 'localhost')])[0], 403)
        for header in self.auth + [('Transfer-Encoding','chunked'), ('Sec-Fetch-Site','cross-site')]:
            self.assertEqual(self.request(path, b'{}', self.auth+[header])[0], 403)
        for i in range(4):
            self.assertEqual(self.request(path, b'{}', self.auth[:i]+self.auth[i+1:])[0], 403)
        for body in (b'', b'[]', b'{"a":1,"a":2}', b'{"a":NaN}', b' '*4097, b'\xff'):
            self.assertEqual(self.request(path, body, self.auth)[0], 400)
        self.assertEqual(self.request(path, b'{}', self.auth+[('Content-Length','2')])[0], 400)
        self.assertEqual(self.request(path+'?x', b'{}', self.auth)[0], 405)
        self.assertEqual(self.request(path, b'{}', self.auth, 'PUT')[0], 405)
        action.assert_not_called()
        self.assertEqual(self.request(path, b'{}', self.auth)[0], 200)
        action.assert_called_once_with({})
