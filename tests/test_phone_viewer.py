import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

import phone_export
import phone_viewer
from phone_schema import FIELDS


def fixture(now):
    return dict(checked=now, rows={k: ['Healthy', 'SECRET_FIXTURE_VALUE', now-3] for k, _, _ in FIELDS},
                log='SECRET_FIXTURE_VALUE', nonce='SECRET_FIXTURE_VALUE')


class Projection(unittest.TestCase):
    def test_fields(self):
        now = int(time.time())
        source = fixture(now)
        source['rows']['NFL prices'][0] = '<script>'
        source['rows']['COOPER health'][0] = 'Attention'
        del source['rows']['ESPN']
        data = phone_export.project(source, now)
        page = phone_viewer.render(data, now).decode()
        for word in ('<script', 'SECRET_FIXTURE_VALUE', '<form', 'href=', 'recovery', '/api/'):
            self.assertNotIn(word, page + json.dumps(data))
        self.assertIn('Attention', page)
        self.assertIn('Unavailable', page)
        self.assertIn(b'Stale snapshot', phone_viewer.render(data, now+300))
        self.assertIn(' · Stale', phone_viewer.render(data, now+300).decode())
        with self.assertRaises(ValueError):
            phone_viewer.render(data, now+3600)
        data['rows'][0][0] = '<script>'
        with self.assertRaises(ValueError):
            phone_viewer.render(data, now)

    def test_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root/'source.json'
            source.write_text(json.dumps(fixture(int(time.time()))))
            phone_export.publish(source, root)
            original = (root/'snapshot.json').read_bytes()
            source.write_text('{}')
            with self.assertRaises(KeyError):
                phone_export.publish(source, root)
            self.assertEqual(original, (root/'snapshot.json').read_bytes())
            self.assertNotIn(b'SECRET_FIXTURE_VALUE', original)


class Origin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import jwt
            from cryptography.hazmat.primitives.asymmetric import rsa
        except ImportError:
            raise unittest.SkipTest('Run mandatory phone suite with requirements-phone.txt')
        cls.jwt = jwt
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key()))
        cls.public.update(kid='test', use='sig')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name).resolve()
        t = int(time.time())
        self.policy = dict(host='summary.example.org', email='owner@example.org',
                           issuer='https://test.cloudflareaccess.com', audience='a'*64,
                           owner_only=True, passkey_only=True)
        self.claims = dict(type='app', email=self.policy['email'], sub='owner',
                           iss=self.policy['issuer'], aud=[self.policy['audience']],
                           iat=t-1, exp=t+3599)
        self.save('policy', self.policy)
        self.save('keys', dict(keys=[self.public], issuer=self.policy['issuer'], updated=t))
        self.save('snapshot', phone_export.project(fixture(t), t))
        server = phone_viewer.HTTPServer(('127.0.0.1', 0), phone_viewer.handler(self.directory, self.directory))
        self.port = server.server_port
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def save(self, name, obj):
        (self.directory/(name+'.json')).write_text(json.dumps(obj))

    def sign(self, **changes):
        return self.jwt.encode(dict(self.claims, **changes), self.key,
                               algorithm='RS256', headers={'kid':'test'})

    def request(self, token=None, path='/', method='GET', host=None, **headers):
        client = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        client.putrequest(method, path, skip_host=True)
        client.putheader('Host', host or self.policy['host'])
        if token:
            client.putheader('Cf-Access-Jwt-Assertion', token)
        for k,v in headers.items():
            client.putheader(k,v)
        client.endheaders()
        response = client.getresponse()
        body = response.read()
        client.close()
        self.assertIn('no-store', response.getheader('Cache-Control'))
        self.assertIn("frame-ancestors 'none'", response.getheader('Content-Security-Policy'))
        return response.status, body

    def test_identity(self):
        t = int(time.time())
        self.assertEqual(self.request(self.sign())[0], 200)
        for token in (None, 'invalid', self.sign()+'X', self.sign(email='other@example.org'),
                      self.sign(aud=['b'*64]), self.sign(iss='https://other.example'),
                      self.sign(type='service'), self.sign(iat=t-100, exp=t-1),
                      self.sign(exp=t+7200), self.sign(iat=t+60)):
            self.assertEqual(self.request(token, **{'Cf-Access-Authenticated-User-Email':
                                                     self.policy['email']}), (403,b''))
        self.save('policy', dict(self.policy, passkey_only=False))
        self.assertEqual(self.request(self.sign()), (403,b''))

    def test_closed(self):
        token = self.sign()
        self.assertEqual(self.request(token, host='example.org'), (403,b''))
        self.assertEqual(self.request(token, Upgrade='websocket'), (403,b''))
        self.assertEqual(self.request(token, **{'Cf-Access-Jwt-Assertion':token}), (403,b''))
        for path in ('/?', '/?action=upload', '/operations', '/api/state', '//',
                     '/api/operations/recovery', '/%2e%2e/', '/%61pi/state', '/ncaa',
                     '/snapshot.json', '/api/generate', '/%2f', '/./'):
            for proof in (None, token):
                self.assertEqual(self.request(proof, path), (403,b''))
        for method in ('HEAD', 'OPTIONS', 'POST', 'PUT', 'PATCH', 'DELETE', 'CONNECT', 'TRACE'):
            self.assertEqual(self.request(token, '/', method), (403,b''))

    def test_stale(self):
        self.save('snapshot', {})
        self.assertEqual(self.request(self.sign())[0], 503)
        self.save('keys', dict(updated=0, keys=[self.public], issuer=self.policy['issuer']))
        self.assertEqual(self.request(self.sign()), (403,b''))

    def test_protected_sports(self):
        from tests.test_phone_games import sample
        data=sample(int(time.time()))
        self.save('games',data)
        self.assertEqual(self.request(self.sign(email='other@example.org')), (403,b''))
        self.assertEqual(self.request(), (403,b''))
        self.assertEqual(self.request(self.sign(),'/games.json'), (403,b''))
        self.assertEqual(self.request(self.sign(),'/#NFL'), (403,b''))
        self.assertIn(b'UIC vs BEL',self.request(self.sign())[1])
        data['NCAA']['rows'][0]['token']='SECRET'
        self.save('games',data)
        body=self.request(self.sign())[1]
        self.assertNotIn(b'SECRET',body)
        self.assertNotIn(b'UIC',body)
        self.assertIn(b'Games snapshot unavailable',body)

    def test_opt_in_phone_duration(self):
        t = int(time.time())
        token = self.sign(iat=t-1, exp=t+43199, nbf=t-1)
        self.assertEqual(self.request(token)[0],403)
        for limit in (43201,43200.0,'43200',True,None):
            self.save('policy',dict(self.policy,phone_session_seconds=limit))
            self.assertEqual(self.request(token)[0],403)
        self.save('policy',dict(self.policy,phone_session_seconds=43200))
        self.assertEqual(self.request(token)[0],200)
        self.assertEqual(self.request(self.sign(iat=t-1,exp=t+1799))[0],200)
        for fields in (dict(exp=t+43200),dict(iat=t-43200,exp=t),dict(nbf=t+90),
                       dict(iat=t+90),dict(email='other@example.org'),dict(aud=['b'*64]),
                       dict(iss='https://other.example'),dict(type='service'),
                       dict(nbf='0'),dict(exp=t+1.5),dict(iat=t-1.5)):
            claims=dict(iat=t-1,exp=t+43199)
            claims.update(fields)
            self.assertEqual(self.request(self.sign(**claims)),(403,b''))
        self.assertEqual(self.request(token+'X'),(403,b''))
        self.save('policy',self.policy)
        self.assertEqual(self.request(token)[0],403)
        self.assertEqual(self.request(self.sign())[0],200)
