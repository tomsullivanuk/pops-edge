"""Portable saved-reader entry point. No jobs, browser or provider on startup."""
import argparse
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
from urllib.parse import parse_qs, urlsplit

import nfl_refresh
import nfl_live
import nfl_periodic_view
import nfl_predictions
import nfl_season_board
from performance_reader import safe_path, MLBReader, NFLReader
from saved_collection import SavedCollection
from upload_inbox import Workflow, stage_legacy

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
    ncaa: Path | None = None

    @classmethod
    def load(cls, file):
        data = json.loads(Path(file).read_bytes(), object_pairs_hook=unique)
        if not isinstance(data, dict) or (set(data) | {"ncaa"}) != set(cls.__annotations__):
            raise ValueError('Specify exactly root, inbox, comparisons, mlb, state and port, optionally ncaa')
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
        if 'ncaa' in paths:
            saved = paths['ncaa']
            if any(saved.is_relative_to(p) or p.is_relative_to(saved)
                   for k, p in paths.items() if k != 'ncaa'):
                raise ValueError('Separate NCAA evidence from other directories')
        return cls(**paths, port=port)


def make_handler(config, *, actions=None, enable_nfl=False, cache=False, operations=False):
    workflow = Workflow(config.root, config.comparisons, config.inbox)
    predictions = nfl_predictions.Predictions(workflow.data, config.comparisons)
    predictions.guard = workflow.lock
    pages = {}
    mlb = MLBReader(config.mlb)
    collection = SavedCollection(config.mlb)
    if (cache or enable_nfl) and any(config.state.is_relative_to(path) or path.is_relative_to(config.state) for path in
                     (config.root, config.mlb, config.comparisons, config.inbox)):
        raise ValueError('Private state must be separate from input directories')
    reader = NFLReader(workflow.data/'performance', schedule_cache_data=config.state if cache else None)
    token = secrets.token_hex(32)
    parent = nfl_refresh.handler(workflow, token, config.mlb, None, nfl_reader=reader)
    enabled = dict(actions or {})
    ops = None
    if operations:
        from reader_operations import Operations
        if enable_nfl:
            raise ValueError('Offline Operations requires NFL actions disabled')
        if '/api/operations/recovery' in enabled:
            raise ValueError('Recovery already bound')
        ops = Operations(config, workflow, reader)
        enabled['/api/operations/recovery'] = ops.recovery.switch
    if enable_nfl:
        enabled.update({
            '/api/nfl/comparisons/refresh': predictions.start,
            '/api/prepare-inputs': workflow.prepare_inputs,
            UPLOAD: lambda payload: stage_legacy(workflow, config.state, payload),
            '/api/generate': workflow.generate,
            '/api/generate-latest': workflow.generate_latest,
            '/api/accounting': workflow.update_accounting,
            '/api/accounting-latest': workflow.accounting_latest,
        })
    if set(enabled) - ACTIONS or not all(map(callable, enabled.values())):
        raise ValueError('Invalid reader action')

    class Handler(parent):
        def setup(self):
            super().setup()
            self.connection.settimeout(15)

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
                if '/api/nfl/comparisons/refresh' in enabled:
                    marker = b'<div id="performanceControls"'
                    data = data.replace(marker, nfl_predictions.COMPARE_HTML.encode()+marker, 1)
                    data = data.replace(b'</body>', nfl_predictions.COMPARE_JS.encode()+b'</body>')
                else:
                    data = data.replace(b'</header>', b'</header><p>Saved reader. NFL actions disabled.</p>', 1)
            if status == 200 and kind.startswith('text/html') and urlsplit(self.path).path in ('/', '/season'):
                links = (b'<nav><a href="/operations">Operations</a> &middot; '
                         b'<a href="/nfl/markets">Scheduled NFL prices and closing benchmarks</a></nav>')
                if config.ncaa is not None:
                    links = links.replace(b'</nav>', b' &middot; <a href="/ncaa">NCAA</a></nav>')
                data = data.replace(b'</header>', b'</header>'+links, 1)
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
            target = urlsplit(self.path)
            try:
                if config.ncaa is not None and target.path in ('/ncaa', '/performance/ncaa'):
                    from ncaa_view import render
                    query = parse_qs(target.query, keep_blank_values=True)
                    html = render(query, performance=target.path == '/performance/ncaa', root=config.ncaa)
                    return self.send(200, html, 'text/html; charset=utf-8')
                if target.path == '/api/nfl/comparisons/status':
                    return self.send(200, predictions.status())
                if target.path == '/api/nfl/sheet-quotes':
                    query = parse_qs(target.query, keep_blank_values=True)
                    if set(query) != {'page'} or len(query['page']) != 1:
                        raise ValueError('Select one saved page')
                    return self.send(200, nfl_live.feed(workflow.data, query['page'][0], pages))
                if target.path == '/season':
                    folders = nfl_predictions.folders(workflow.data, config.comparisons)
                    view = nfl_season_board.assemble(workflow.data, folders, workflow.candidate,
                                                     additional_schedule_root=config.comparisons)
                    html = nfl_live.bind(nfl_season_board.render(view), view, pages)
                    html = html.replace('</body>', '<script src="/navigation-state.js"></script></body>')
                    return self.send(200, html.encode(), 'text/html; charset=utf-8')
                if target.path == '/operations':
                    body = ops.render(token) if ops else nfl_periodic_view.operations(workflow.data)
                    return self.send(200, body, 'text/html; charset=utf-8')
                if target.path == '/nfl/markets':
                    return self.send(200, nfl_periodic_view.market_page(workflow.data), 'text/html; charset=utf-8')
                if target.path == '/performance/mlb':
                    query = parse_qs(target.query, keep_blank_values=True)
                    return self.send(200, mlb.render(query, saved_collection=collection), 'text/html; charset=utf-8')
                if target.path == '/api/mlb/performance/update':
                    return self.send(200, collection.status())
                match = re.fullmatch(r'/performance/mlb/update/evidence/([0-9a-f]{32})/collection[.]json', target.path)
                if match:
                    return self.send(200, collection.download(match[1]), 'application/octet-stream')
            except nfl_live.BAD:
                if target.path == '/nfl/markets':
                    return self.send(503, b'<p>Scheduled prices unavailable. <a href="/operations">Check Operations</a>.</p>',
                                     'text/html; charset=utf-8')
                return self.send(400, {'error': 'Saved data unavailable or invalid'})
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

    Handler.ops = ops
    Handler.reader = reader
    Handler.workflow = workflow
    return Handler


class ReaderServer(ThreadingHTTPServer):
    daemon_threads = False

    def server_close(self):
        super().server_close()
        self.RequestHandlerClass.reader.cache.clear()


def server(config, *, enable_nfl=False, cache=False, operations=False):
    return ReaderServer((HOST, config.port), make_handler(config, enable_nfl=enable_nfl, cache=cache, operations=operations))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--enable-nfl-actions', action='store_true')
    parser.add_argument('--schedule-cache', action='store_true')
    parser.add_argument('--offline-operations', action='store_true',
                        help='Private dashboard and one startup read. No scheduler.')
    args = parser.parse_args()
    if args.offline_operations and args.enable_nfl_actions:
        parser.error('Offline Operations requires NFL actions disabled')
    with server(Config.load(args.config), enable_nfl=args.enable_nfl_actions, cache=args.schedule_cache,
                operations=args.offline_operations) as http:
        if args.offline_operations:
            ops = http.RequestHandlerClass.ops
            ops.startup()
            ops.preload.step()
        print(f'http://{HOST}:{http.server_port}/', flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
