"""Short-lived, per-Discord-user Google Calendar consent for the sandbox bot.

Run behind HTTPS. Google tokens and browser sessions stay in memory only.
This does not use the operator's Google account or request Calendar writes.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import html
import importlib.util
import json
from pathlib import Path
import secrets
import time
import sys
from urllib.parse import urlsplit

from aiohttp import web
from google_auth_oauthlib.flow import Flow

SCOPES = (
    'https://www.googleapis.com/auth/calendar.calendarlist.readonly',
    'https://www.googleapis.com/auth/calendar.events.readonly',
)
TAIPEI = timezone(timedelta(hours=8))
COOKIE = '__Host-clubflow'


class ConsentError(Exception):
    """Safe user-facing errors, without provider responses or credentials."""


@dataclass(frozen=True)
class PortalConfig:
    client_id: str = ''
    client_secret: str = ''
    base_url: str = ''
    port: int = 8765
    gateway_secret: str = ''

    @property
    def enabled(self):
        return bool(self.client_id and self.client_secret and self.base_url)

    def validate(self):
        values = (self.client_id, self.client_secret, self.base_url)
        if any(values) and not all(values):
            raise ValueError('Google OAuth 必須同時設定 Client ID、Secret 及 HTTPS 網址。')
        if not 1024 <= self.port <= 65535:
            raise ValueError('OAuth 連接埠必須介於 1024 與 65535。')
        if self.gateway_secret and (len(self.gateway_secret)<32 or not self.gateway_secret.isascii()):
            raise ValueError('HTTPS relay secret 必須至少 32 個 ASCII 字元。')
        if self.enabled:
            p = urlsplit(self.base_url)
            if (p.scheme != 'https' or not p.hostname or p.username or p.password
                    or p.path not in ('', '/') or p.query or p.fragment
                    or self.base_url.endswith('/')):
                raise ValueError('OAuth 網址必須是固定 HTTPS origin，且結尾不可有斜線。')


def reader_module():
    path = Path(__file__).resolve().parents[1] / 'hermes/calendar_api/reader.py'
    spec = importlib.util.spec_from_file_location('portal_calendar_reader', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def event_candidate(event, now=None):
    """Manual reviewer selection: timed future events, converted to Taipei."""
    now = now or datetime.now(TAIPEI)
    try:
        start = reader_module().instant(event['start']['dateTime'])
        end = reader_module().instant(event['end']['dateTime'])
        title = event.get('summary', '').strip()
        location = event.get('location', '').strip()
        if (event.get('status') != 'confirmed' or not event.get('id') or not title
                or not location or not now < start < now + timedelta(days=7) or end <= start
                or len(title) > 150 or len(location) > 250):
            raise ValueError()
    except (KeyError, TypeError, AttributeError, ValueError):
        raise ConsentError('請選未來七天內、已確認且有標題、開始／結束時間與地點的活動；不支援全天活動。') from None
    # This is a personal trial, not the club's automatic class deadline rule.
    return {'class_date': start.date().isoformat(), 'start': start.isoformat(),
            'end': end.isoformat(), 'deadline': start.isoformat(), 'location': location,
            'event_title': title, 'source': 'Google Calendar（本人授權）'}


def fingerprint(event):
    return hashlib.sha256(json.dumps({k: event.get(k) for k in
        ('id', 'summary', 'status', 'start', 'end', 'location')},
        sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class CalendarPortal:
    def __init__(self, config: PortalConfig, *, api_factory=None):
        config.validate()
        self.config = config
        self.api_factory = api_factory or reader_module().CalendarAPI
        self.tickets, self.sessions, self.connections = {}, {}, {}
        self.expiry_handles = set()
        self.runner = None
        self.app = web.Application(middlewares=[self.guard], client_max_size=8192)
        self.app.add_routes([
            web.get('/connect', self.landing), web.post('/begin', self.begin),
            web.get('/oauth/google/callback', self.callback),
            web.get('/calendars', self.calendars), web.post('/events', self.events),
            web.post('/select', self.select),
        ])

    def prune(self):
        now = time.time()
        for mapping in (self.tickets, self.sessions, self.connections):
            for key in list(mapping):
                if mapping[key]['expires'] <= now:
                    del mapping[key]

    def expire_after(self, seconds):
        def expire():
            self.expiry_handles.discard(handle)
            self.prune()
        handle = asyncio.get_running_loop().call_later(max(0, seconds) + 0.01, expire)
        self.expiry_handles.add(handle)

    def issue_link(self, user_id):
        if not self.config.enabled:
            raise ConsentError('提供者尚未設定試玩專用的 Google OAuth 網址與憑證。')
        self.prune()
        # One active onboarding link and browser session per Discord user.
        for mapping in (self.tickets, self.sessions):
            for key, row in list(mapping.items()):
                if row['user_id'] == int(user_id):
                    del mapping[key]
        if len(self.tickets) + len(self.sessions) >= 1000:
            raise ConsentError('目前連線過多，請稍後再試。')
        ticket = secrets.token_urlsafe(32)
        self.tickets[ticket] = {'user_id': int(user_id), 'expires': time.time() + 300}
        self.expire_after(300)
        return self.config.base_url + '/connect?t=' + ticket

    def flow(self):
        return Flow.from_client_config({'web': {
            'client_id': self.config.client_id, 'client_secret': self.config.client_secret,
            'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
            'token_uri': 'https://oauth2.googleapis.com/token',
        }}, scopes=list(SCOPES),
            redirect_uri=self.config.base_url + '/oauth/google/callback',
            autogenerate_code_verifier=True)

    @web.middleware
    async def guard(self, request, handler):
        # HTML form POSTs under no-referrer send Origin:null, breaking our CSRF guard.
        # strict-origin preserves the origin without leaking ticket/code URL paths.
        headers = {'Cache-Control': 'no-store', 'Referrer-Policy': 'strict-origin',
                   'X-Content-Type-Options': 'nosniff',
                   'Content-Security-Policy': "default-src 'none'; form-action 'self' https://accounts.google.com; frame-ancestors 'none'; base-uri 'none'"}
        try:
            # Do not trust arbitrary Host/Forwarded headers from a public tunnel.
            expected_host=urlsplit(self.config.base_url).netloc
            if self.config.gateway_secret:
                if (not secrets.compare_digest(request.headers.get('X-ClubFlow-Proxy-Token',''),self.config.gateway_secret)
                        or request.headers.get('X-ClubFlow-Original-Host') != expected_host):
                    raise web.HTTPForbidden()
            elif request.host != expected_host:
                raise web.HTTPForbidden()
            if request.method == 'POST' and request.headers.get('Origin') != self.config.base_url:
                raise web.HTTPForbidden()
            self.prune()
            response = await handler(request)
        except ConsentError as exc:
            response = self.page(html.escape(str(exc)), status=400)
        except web.HTTPException as exc:
            response = exc
        except Exception:
            # OAuth exceptions may contain authorization codes or response bodies.
            response = self.page('操作未完成。請回 Discord 重新連線；不會自動重送。', status=502)
        if isinstance(response, web.HTTPException):
            response = web.Response(status=response.status, text=response.text, headers=response.headers)
        response.headers.update(headers)
        return response

    @staticmethod
    def page(body, status=200):
        return web.Response(text='<!doctype html><html lang="zh-Hant"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>ClubFlow 日曆試玩</title><h1>ClubFlow 日曆試玩</h1>' + body + '</html>',
            content_type='text/html', status=status)

    def session(self, request):
        row = self.sessions.get(request.cookies.get(COOKIE, ''))
        if not row:
            raise ConsentError('頁面已到期，請回 Discord 使用 /try connect_calendar。')
        return row

    async def form(self, request):
        row = self.session(request)
        data = await request.post()
        if not secrets.compare_digest(str(data.get('csrf', '')), row['csrf']):
            raise web.HTTPForbidden()
        return row, data

    def connection(self, user_id):
        self.prune()
        row = self.connections.get(int(user_id))
        if not row:
            raise ConsentError('日曆尚未連線或已到期，請使用 /try connect_calendar。')
        return row

    async def landing(self, request):
        ticket = request.query.get('t', '')
        row = self.tickets.pop(ticket, None)
        if not row:
            raise ConsentError('連結無效或已使用，請回 Discord 重新產生。')
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.sessions[sid] = {**row, 'csrf': csrf, 'expires': time.time() + 600}
        self.expire_after(600)
        response = self.page('<p>此連線綁定發出連結的 Discord 使用者。請勿轉傳連結。'
            'Google 只授權讀取日曆清單與活動，不修改日曆。'
            '憑證只保留在記憶體，最長一小時，程式重啟即清除。'
            '活動資料須經你選擇確認後才供 Discord 建立簽到。</p>'
            f'<form method="post" action="/begin"><input type="hidden" name="csrf" value="{csrf}">'
            '<button>使用自己的 Google 授權</button></form>')
        response.set_cookie(COOKIE, sid, httponly=True, secure=True, samesite='Lax', max_age=3600, path='/')
        return response

    async def begin(self, request):
        row, _ = await self.form(request)
        flow = self.flow()
        url, state = flow.authorization_url(access_type='online', prompt='select_account consent')
        row.update(flow=flow, state=state)
        return web.HTTPSeeOther(url)

    async def callback(self, request):
        row = self.session(request)
        expected = row.pop('state', None)
        flow = row.pop('flow', None)
        if not expected or not secrets.compare_digest(expected, request.query.get('state', '')):
            raise ConsentError('授權狀態不符，請重新連線。')
        if request.query.get('error') or not request.query.get('code'):
            raise ConsentError('Google 授權未完成。')
        await asyncio.to_thread(flow.fetch_token, code=request.query['code'], timeout=20)
        if self.sessions.get(request.cookies.get(COOKIE, '')) is not row:
            raise ConsentError('連線已清除，請重新授權。')
        credentials = flow.credentials
        granted = set(credentials.granted_scopes or credentials.scopes or [])
        if not set(SCOPES) <= granted:
            raise ConsentError('未取得兩項必要的日曆唯讀權限。')
        remaining = (credentials.expiry.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).total_seconds()
        expires = time.time() + min(3600, remaining)
        if expires <= time.time():
            raise ConsentError('Google 授權已到期。')
        self.connections[row['user_id']] = {'token': credentials.token, 'expires': expires}
        row['expires'] = expires
        self.expire_after(expires - time.time())
        return web.HTTPSeeOther('/calendars')

    async def calendars(self, request):
        row = self.session(request)
        connection = self.connection(row['user_id'])
        calendars, _ = await asyncio.to_thread(self.api_factory(connection['token']).calendars)
        row['calendars'] = [c for c in calendars if c.get('accessRole') in ('reader', 'writer', 'owner')]
        choices = ''.join(f'<option value="{i}">{html.escape(str(c.get("summary", "未命名")))}</option>'
                          for i, c in enumerate(row['calendars']))
        return self.page('<p>選擇要測試的日曆。接下來讀取未來七天活動，時間統一顯示為台灣時間。</p>'
            f'<form method="post" action="/events"><input type="hidden" name="csrf" value="{row["csrf"]}">'
            f'<select name="calendar">{choices}</select><button>讀取活動</button></form>')

    @staticmethod
    def index(data, key, rows):
        try:
            index = int(data[key])
            if not 0 <= index < len(rows):
                raise ValueError()
            return rows[index]
        except (ValueError, KeyError, TypeError):
            raise ConsentError('選項無效，請重新讀取日曆。') from None

    async def events(self, request):
        row, data = await self.form(request)
        calendar = self.index(data, 'calendar', row.get('calendars', []))
        connection = self.connection(row['user_id'])
        now = datetime.now(TAIPEI)
        events, _ = await asyncio.to_thread(self.api_factory(connection['token']).events,
            calendar['id'], now, now + timedelta(days=7))
        options = []
        for event in events:
            try:
                candidate = event_candidate(event, now)
            except ConsentError:
                continue
            options.append((event, candidate))
        row.update(calendar_id=calendar['id'], events=options)
        choices = ''.join(f'<option value="{i}">{html.escape(c["event_title"])} | '
            f'{html.escape(c["start"])} | {html.escape(c["location"])}</option>' for i, (_, c) in enumerate(options))
        return self.page('<p>只列未來七天內有完整時間與地點的活動。'
            '按確認後，回 Discord 使用 /try sign source:google，會將你選擇的活動標題、日期、時間、地點'
            '貼到共用的 #clubflow-sign；只指定你本人、不記點。請選可公開的測試活動。</p>'
            f'<form method="post" action="/select"><input type="hidden" name="csrf" value="{row["csrf"]}">'
            f'<select name="event">{choices}</select><button>確認可貼至試玩頻道</button></form>'
            '<p>沒有選項時，請在自己的日曆新增未來七天內、有地點的測試活動，再重新讀取。</p>')

    async def select(self, request):
        row, data = await self.form(request)
        event, _ = self.index(data, 'event', row.get('events', []))
        connection = self.connection(row['user_id'])
        connection['selection'] = {'calendar_id': row['calendar_id'], 'event_id': event['id'],
                                   'fingerprint': fingerprint(event)}
        return self.page('<p>已確認選擇。請回 Discord 使用 <code>/try sign source:google</code>。'
                         '建立前會再讀取活動；資料變動時需重新確認。</p>')

    async def selected_candidate(self, user_id):
        connection = self.connection(user_id)
        selection = connection.get('selection')
        if not selection:
            raise ConsentError('請先完成網頁選擇日曆、活動與公開確認。')
        now = datetime.now(TAIPEI)
        events, _ = await asyncio.to_thread(self.api_factory(connection['token']).events,
            selection['calendar_id'], now, now + timedelta(days=7))
        if (self.connections.get(int(user_id)) is not connection
                or connection.get('selection') is not selection or connection['expires'] <= time.time()):
            raise ConsentError('連線或活動選擇已變更，請重新確認。')
        matches = [e for e in events if e.get('id') == selection['event_id']]
        if len(matches) != 1 or fingerprint(matches[0]) != selection['fingerprint']:
            connection.pop('selection', None)
            raise ConsentError('活動已變更或取消，請重新連線並確認活動。')
        return event_candidate(matches[0], now)

    def disconnect(self, user_id):
        for mapping in (self.tickets, self.sessions):
            for key, row in list(mapping.items()):
                if row['user_id'] == int(user_id):
                    del mapping[key]
        self.connections.pop(int(user_id), None)

    async def start(self):
        if self.config.enabled:
            self.runner = web.AppRunner(self.app, access_log=None)
            await self.runner.setup()
            await web.TCPSite(self.runner, '127.0.0.1', self.config.port).start()

    async def close(self):
        for handle in self.expiry_handles:
            handle.cancel()
        self.expiry_handles.clear()
        if self.runner:
            await self.runner.cleanup()
        self.tickets.clear()
        self.sessions.clear()
        self.connections.clear()
