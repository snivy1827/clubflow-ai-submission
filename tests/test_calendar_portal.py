"""Real loopback HTTP consent routes, with a synthetic Google provider only."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bot-source'))
from calendar_portal import CalendarPortal, PortalConfig, ConsentError, SCOPES, event_candidate


class FakeAPI:
    data = {}
    def __init__(self, token): self.token = token
    def calendars(self):
        return [{'id': self.token + '-calendar', 'summary': '<private calendar>', 'accessRole': 'owner'}], 1
    def events(self, calendar_id, start, end):
        if calendar_id != self.token + '-calendar':
            raise AssertionError('Cross-account calendar read')
        return deepcopy(self.data[self.token]), 1


class FakeFlow:
    def authorization_url(self, **kwargs):
        assert kwargs['access_type'] == 'online'
        return 'https://accounts.google.com/synthetic', 'synthetic-state'
    def fetch_token(self, **kwargs):
        assert kwargs['code'] == 'synthetic-code'
        self.credentials = SimpleNamespace(token='user-a', scopes=list(SCOPES), granted_scopes=list(SCOPES),
            expiry=(datetime.now(timezone.utc) + timedelta(hours=1)).replace(tzinfo=None))


class PortalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.portal = CalendarPortal(PortalConfig('test-client', 'test-secret', 'https://portal.example'),
                                     api_factory=FakeAPI)
        self.client = TestClient(TestServer(self.portal.app))
        await self.client.start_server()
        start = datetime.now(timezone.utc) + timedelta(days=2)
        self.event = {'id': 'test-event', 'status': 'confirmed', 'summary': '<script>private</script>',
                      'start': {'dateTime': start.isoformat()},
                      'end': {'dateTime': (start + timedelta(hours=1)).isoformat()}, 'location': '測試教室'}
        FakeAPI.data = {'user-a': [self.event], 'user-b': [{**self.event, 'id': 'b-event'}]}

    async def asyncTearDown(self):
        await self.client.close()
        await self.portal.close()

    def headers(self, cookie=None):
        return {'Host': 'portal.example', 'Origin': 'https://portal.example',
                **({'Cookie': cookie} if cookie else {})}

    async def session(self, user_id=101):
        link = self.portal.issue_link(user_id)
        response = await self.client.get('/connect?' + link.split('?', 1)[1], headers=self.headers())
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers['Referrer-Policy'], 'strict-origin')
        cookie = response.headers['Set-Cookie'].split(';')[0]
        sid = cookie.split('=', 1)[1]
        return link, cookie, self.portal.sessions[sid]

    async def test_full_http_oauth_selection_and_second_api_read(self):
        _, cookie, row = await self.session()
        with patch.object(self.portal, 'flow', return_value=FakeFlow()):
            response = await self.client.post('/begin', data={'csrf': row['csrf']},
                headers=self.headers(cookie), allow_redirects=False)
        self.assertEqual(response.status, 303)
        self.assertIn("form-action 'self' https://accounts.google.com;",response.headers['Content-Security-Policy'])
        response = await self.client.get('/oauth/google/callback?state=synthetic-state&code=synthetic-code',
            headers=self.headers(cookie), allow_redirects=False)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.headers['Location'], '/calendars')
        response = await self.client.get('/calendars', headers=self.headers(cookie))
        self.assertIn('&lt;private calendar&gt;', await response.text())
        response = await self.client.post('/events', data={'csrf': row['csrf'], 'calendar': '0'},
            headers=self.headers(cookie))
        body = await response.text()
        self.assertEqual(response.status, 200)
        self.assertIn('&lt;script&gt;', body)
        self.assertNotIn('<script>', body)
        response = await self.client.post('/select', data={'csrf': row['csrf'], 'event': '0'},
            headers=self.headers(cookie))
        self.assertEqual(response.status, 200)
        candidate = await self.portal.selected_candidate(101)
        self.assertEqual(candidate['source'], 'Google Calendar（本人授權）')
        self.assertEqual(candidate['location'], '測試教室')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    async def test_ticket_single_use_and_cookie_security(self):
        link, cookie, row = await self.session()
        response = await self.client.get('/connect?' + link.split('?', 1)[1], headers=self.headers())
        self.assertEqual(response.status, 400)
        self.assertEqual(row['user_id'], 101)
        self.assertNotIn('user-a', cookie)

    async def test_wrong_origin_and_csrf_are_rejected(self):
        _, cookie, row = await self.session()
        response = await self.client.post('/begin', data={'csrf': row['csrf']},
            headers={**self.headers(cookie), 'Origin': 'https://attacker.example'})
        self.assertEqual(response.status, 403)
        response = await self.client.post('/begin', data={'csrf': row['csrf']},
            headers={**self.headers(cookie), 'Origin': 'null'})
        self.assertEqual(response.status, 403)
        response = await self.client.post('/begin', data={'csrf': 'wrong'}, headers=self.headers(cookie))
        self.assertEqual(response.status, 403)

    async def test_callback_without_browser_or_matching_state_cannot_link(self):
        _, cookie, row = await self.session()
        row.update(state='correct', flow=FakeFlow())
        response = await self.client.get('/oauth/google/callback?state=wrong&code=synthetic-code',
            headers=self.headers(cookie))
        self.assertEqual(response.status, 400)
        self.assertFalse(self.portal.connections)
        response = await self.client.get('/oauth/google/callback?state=correct&code=synthetic-code',
            headers=self.headers())
        self.assertEqual(response.status, 400)

    async def test_cross_user_selection_and_disconnect_are_isolated(self):
        self.portal.connections[101] = {'token': 'user-a', 'expires': time.time() + 600}
        self.portal.connections[102] = {'token': 'user-b', 'expires': time.time() + 600}
        _, _, row = await self.session(101)
        row.update(calendar_id='user-a-calendar', events=[(self.event, {})])
        self.portal.disconnect(101)
        with self.assertRaises(ConsentError): self.portal.connection(101)
        self.assertEqual(self.portal.connection(102)['token'], 'user-b')
        with self.assertRaises(ConsentError): await self.portal.selected_candidate(102)

    async def test_changed_event_requires_new_confirmation(self):
        from calendar_portal import fingerprint
        self.portal.connections[101] = {'token': 'user-a', 'expires': time.time() + 600,
            'selection': {'calendar_id': 'user-a-calendar', 'event_id': self.event['id'],
                          'fingerprint': fingerprint(self.event)}}
        FakeAPI.data['user-a'][0]['location'] = '已變更教室'
        with self.assertRaises(ConsentError): await self.portal.selected_candidate(101)
        self.assertNotIn('selection', self.portal.connections[101])

    async def test_expired_connections_and_links_are_removed(self):
        self.portal.connections[101] = {'token': 'expired', 'expires': time.time() - 1}
        self.portal.tickets['old'] = {'user_id': 101, 'expires': time.time() - 1}
        with self.assertRaises(ConsentError): self.portal.connection(101)
        self.assertFalse(self.portal.tickets)

    async def test_bad_host_does_not_consume_ticket(self):
        link = self.portal.issue_link(101)
        response = await self.client.get('/connect?' + link.split('?', 1)[1], headers={'Host': 'attacker.example'})
        self.assertEqual(response.status, 403)
        self.assertEqual(len(self.portal.tickets), 1)

    async def test_new_link_invalidates_old_session(self):
        _, cookie, _ = await self.session()
        self.portal.issue_link(101)
        response = await self.client.get('/calendars', headers=self.headers(cookie))
        self.assertEqual(response.status, 400)

    async def test_gateway_requires_secret_even_if_host_is_forged(self):
        self.portal.config=PortalConfig('test-client','test-secret','https://portal.example',
                                      gateway_secret='synthetic-relay-key-only-for-tests')
        link=self.portal.issue_link(101)
        path='/connect?'+link.split('?',1)[1]
        response=await self.client.get(path,headers=self.headers())
        self.assertEqual(response.status,403)
        response=await self.client.get(path,headers={**self.headers(),
            'X-ClubFlow-Proxy-Token':self.portal.config.gateway_secret,
            'X-ClubFlow-Original-Host':'portal.example','Host':'synthetic.trycloudflare.com'})
        self.assertEqual(response.status,200)


class EventTests(unittest.TestCase):
    def test_all_day_events_rejected(self):
        with self.assertRaises(ConsentError):
            event_candidate({'id': 'all-day', 'start': {'date': '2099-01-01'}})

    def test_mixed_or_http_oauth_configuration_rejected(self):
        for config in (PortalConfig('id'), PortalConfig('id', 'secret', 'http://localhost:8765'),
                       PortalConfig('id', 'secret', 'https://example.com/path')):
            with self.assertRaises(ValueError): config.validate()


if __name__ == '__main__': unittest.main()
