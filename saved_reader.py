"""Portable saved-reader entry point. No jobs, browser or provider on startup."""
import argparse
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit

import nfl_refresh
from performance_reader import safe_path

HOST = '127.0.0.1'
UPLOAD = '/api/nfl/upload'
ACTIONS = frozenset((
    '/api/prepare-inputs', UPLOAD, '/api/generate', '/api/generate-latest',
    '/api/accounting', '/api/accounting-latest', '/api/nfl/comparisons/refresh',
    '/api/operations/recovery',
))


def unique(items):
    result = {}
    for name, value in items:
        if name in result:
            raise ValueError('Duplicate key')
        result[name] = value
    return result


def invalid(value):
    raise ValueError('Invalid JSON constant')


@dataclass(frozen=True)
class Config:
    root: Path
    inbox: Path
    comparisons: Path
    mlb: Path
    state: Path
    port: int

    @classmethod
    def load(cls, file):
        data = json.loads(Path(file).read_bytes(), object_pairs_hook=unique)
        if not isinstance(data, dict) or set(data) != set(cls.__annotations__):
            raise ValueError('Specify exactly root, inbox, comparisons, mlb, state and port')
        port = data.pop('port')
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError('Invalid loopback port')
        paths = {}
        for name, raw in data.items():
            if not isinstance(raw, str) or not Path(raw).is_absolute():
                raise ValueError('Use absolute directories')
            path = Path(raw)
            if path.is_symlink() or not path.is_dir():
                raise ValueError('Missing or aliased directory: ' + name)
            paths[name] = path.resolve(strict=True)
        if not safe_path(paths['root'], 'Data/NFL').is_dir():
            raise ValueError('Missing NFL data directory')
        if len(set(paths.values())) != len(paths):
            raise ValueError('Use distinct configured directories')
        return cls(**paths, port=port)


def make_handler(config, *, actions=None):
    workflow = nfl_refresh.Workflow(config.root, config.inbox, comparison_store=config.comparisons)
    token = secrets.token_hex(32)
    parent = nfl_refresh.handler(workflow, token, config.mlb, None)
    enabled = dict(actions or {})
    if set(enabled) - ACTIONS or not all(map(callable, enabled.values())):
        raise ValueError('Invalid reader action')

    class Handler(parent):
        def trusted(self, write=False):
            host = f'{HOST}:{self.server.server_port}'
            headers = self.headers
            sites = headers.get_all('Sec-Fetch-Site') or []
            if headers.get_all('Host') != [host] or len(sites) > 1 or 'cross-site' in sites:
                return False
            if not write:
                return True
            tokens = headers.get_all('X-Pops-Token') or []
            return (headers.get_all('Origin') == ['http://' + host]
                    and headers.get_all('Content-Type') == ['application/json']
                    and 'Transfer-Encoding' not in headers and len(tokens) == 1
                    and tokens[0].isascii() and secrets.compare_digest(tokens[0], token))

        def send(self, status, data, kind='application/json'):
            if status == 200 and kind.startswith('text/html') and urlsplit(self.path).path == '/':
                # Initial navigation and window focus may inspect but never hydrate files.
                data = data.replace(b"await api('/api/prepare-inputs',{retry})",
                                    b"(retry ? await api('/api/prepare-inputs',{retry}) : await api('/api/state'))")
            return super().send(status, data, kind)

        def do_GET(self):
            if not self.trusted():
                return self.send(403, {'error': 'Local access only'})
            if urlsplit(self.path).path == '/predictions/nfl':
                self.send_response(303)
                self.send_header('Location', '/')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            return super().do_GET()

        def do_POST(self):
            if not self.trusted(True):
                return self.send(403, {'error': 'Local action required'})
            if self.path not in enabled:
                return self.unsupported()
            try:
                sizes = self.headers.get_all('Content-Length') or []
                limit = 12 * 1024 * 1024 if self.path == UPLOAD else 4096
                if (len(sizes) != 1 or not re.fullmatch('[0-9]+', sizes[0])
                        or not 0 < int(sizes[0]) <= limit):
                    raise ValueError('Invalid request size')
                self.connection.settimeout(15)
                raw = self.rfile.read(int(sizes[0]))
                if len(raw) != int(sizes[0]):
                    raise ValueError('Incomplete request')
                payload = json.loads(raw.decode('utf-8'), object_pairs_hook=unique, parse_constant=invalid)
                if not isinstance(payload, dict):
                    raise ValueError('Expected an object')
                result = enabled[self.path](payload)
            except (ValueError, TypeError, KeyError, OSError, RecursionError):
                return self.send(400, {'error': 'Invalid request or action unavailable'})
            return self.send(200, result)

        def unsupported(self):
            return self.send(405, {'error': 'Action unavailable'})

        do_PUT = do_PATCH = do_DELETE = unsupported

    Handler.workflow = workflow
    return Handler


def server(config):
    return ThreadingHTTPServer((HOST, config.port), make_handler(config))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    args = parser.parse_args()
    with server(Config.load(args.config)) as http:
        print(f'http://{HOST}:{http.server_port}/', flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
