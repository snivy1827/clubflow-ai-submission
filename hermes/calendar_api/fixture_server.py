"""Loopback-only synthetic Calendar HTTP server. No real credentials or Google calls."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit


@contextmanager
def fixture_server(payload=None):
    if payload is None:
        payload = json.loads((Path(__file__).parent / 'fixtures' / 'calendar.json').read_text(encoding='utf-8'))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            self.server.calls.append({'method': 'GET', 'path': url.path, 'query': query})
            page = query.get('pageToken', [''])[0]
            if self.headers.get('Authorization') != 'Bearer synthetic-test-token':
                status, body = 401, {}
            elif url.path == '/calendar/v3/users/me/calendarList':
                status, body = 200, payload['calendars'].get(page, {})
            elif url.path == '/calendar/v3/calendars/synthetic-club-calendar/events':
                status, body = payload.get('event_status', 200), payload['events'].get(page, {})
            else:
                status, body = 404, {}
            encoded = json.dumps(body).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.calls = []
    server.root = f'http://127.0.0.1:{server.server_port}/calendar/v3'
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
