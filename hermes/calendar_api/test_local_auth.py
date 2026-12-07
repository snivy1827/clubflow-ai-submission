import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import local_auth as auth


class LocalCalendarAuthTests(unittest.TestCase):
    def test_explicit_login_uses_readonly_pkce_and_loopback_then_saves(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(auth.InstalledAppFlow, 'from_client_config') as create:
            folder = Path(tmp)/'private'; folder.mkdir()
            client = folder/'client.json'
            client.write_text(json.dumps({'installed': {
                'client_id': 'synthetic', 'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
                'token_uri': 'https://oauth2.googleapis.com/token'}}))
            creds = Mock(granted_scopes=list(auth.SCOPES))
            creds.to_json.return_value = '{"synthetic": true}'
            create.return_value.run_local_server.return_value = creds
            token = folder/'token.json'
            auth.login(client, token)
            self.assertTrue(create.call_args.kwargs['autogenerate_code_verifier'])
            self.assertEqual(set(create.call_args.kwargs['scopes']), set(auth.SCOPES))
            options = create.return_value.run_local_server.call_args.kwargs
            self.assertEqual((options['host'], options['port']), ('127.0.0.1', 0))
            self.assertEqual(options['timeout_seconds'], 600)
            self.assertNotIn('{url}', options['authorization_prompt_message'])
            self.assertTrue(json.loads(token.read_text())['synthetic'])

    def test_custom_consent_wait_is_used(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(auth.InstalledAppFlow, 'from_client_config') as create:
            folder = Path(tmp)/'private'; folder.mkdir()
            client = folder/'client.json'
            client.write_text(json.dumps({'installed': {
                'client_id': 'synthetic', 'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
                'token_uri': 'https://oauth2.googleapis.com/token'}}))
            creds = Mock(granted_scopes=list(auth.SCOPES))
            creds.to_json.return_value = '{"synthetic": true}'
            create.return_value.run_local_server.return_value = creds
            auth.login(client, folder/'token.json', timeout_seconds=1200)
            self.assertEqual(create.return_value.run_local_server.call_args.kwargs['timeout_seconds'], 1200)

    def test_invalid_consent_wait_rejected_before_client_or_browser(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(auth.InstalledAppFlow, 'from_client_config') as create:
            folder = Path(tmp)/'private'
            for value in (True, 0, 29, 1801, '600'):
                with self.subTest(value=value), self.assertRaisesRegex(auth.LocalAuthError, 'LOGIN_TIMEOUT'):
                    auth.login(folder/'missing-client.json', folder/'token.json', timeout_seconds=value)
            create.assert_not_called()

    def test_timed_out_consent_is_actionable_and_leaves_no_token(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(auth.InstalledAppFlow, 'from_client_config') as create, patch.object(auth, 'monotonic', side_effect=[1000, 1600]):
            folder = Path(tmp)/'private'; folder.mkdir()
            client = folder/'client.json'
            client.write_text(json.dumps({'installed': {
                'client_id': 'synthetic', 'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
                'token_uri': 'https://oauth2.googleapis.com/token'}}))
            create.return_value.run_local_server.side_effect = AttributeError('no callback received')
            token = folder/'token.json'
            with self.assertRaisesRegex(auth.LocalAuthError, 'GOOGLE_LOGIN_TIMED_OUT_RUN_LOGIN_AGAIN'):
                auth.login(client, token)
            self.assertFalse(token.exists())

    def test_refuses_credentials_outside_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(auth.LocalAuthError):
                auth.private_path(Path(tmp)/'token.json')

    def test_missing_login_does_not_start_browser(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(auth.InstalledAppFlow, 'from_client_config') as flow:
            with self.assertRaisesRegex(auth.LocalAuthError, 'LOGIN_REQUIRED'):
                auth.load_credentials(Path(tmp)/'private/token.json')
            flow.assert_not_called()

    def test_login_rejects_web_client_before_browser(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(auth.InstalledAppFlow, 'from_client_config') as flow:
            folder = Path(tmp)/'private'; folder.mkdir()
            client = folder/'client.json'; client.write_text('{"web": {}}')
            with self.assertRaisesRegex(auth.LocalAuthError, 'DESKTOP_CLIENT'):
                auth.login(client, folder/'token.json')
            flow.assert_not_called()

    def test_login_does_not_overwrite_existing_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/'private'; folder.mkdir()
            token = folder/'token.json'; token.write_text('existing')
            with self.assertRaisesRegex(auth.LocalAuthError, 'TOKEN_FILE_EXISTS'):
                auth.login(folder/'client.json', token)
            self.assertEqual(token.read_text(), 'existing')

    def test_extra_scopes_not_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            creds = Mock(granted_scopes=[*auth.SCOPES, 'https://www.googleapis.com/auth/calendar'])
            token = Path(tmp)/'private/token.json'
            with self.assertRaisesRegex(auth.LocalAuthError, 'READ_ONLY_SCOPES'):
                auth.save_credentials(creds, token)
            self.assertFalse(token.exists())

    def test_untrusted_refresh_endpoint_not_used(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(auth.Credentials, 'from_authorized_user_info') as load:
            folder = Path(tmp)/'private'; folder.mkdir()
            token = folder/'token.json'
            token.write_text(json.dumps({'scopes': auth.SCOPES, 'token_uri': 'https://example.invalid/token'}))
            with self.assertRaisesRegex(auth.LocalAuthError, 'INVALID_LOCAL'):
                auth.load_credentials(token)
            load.assert_not_called()

    def test_expired_credentials_refresh_without_browser_and_persist(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(auth.Credentials, 'from_authorized_user_info') as load, patch.object(auth, 'Request'), patch.object(auth.InstalledAppFlow, 'from_client_config') as flow:
            folder = Path(tmp)/'private'; folder.mkdir()
            token = folder/'token.json'
            data = {'scopes': list(auth.SCOPES), 'token_uri': 'https://oauth2.googleapis.com/token'}
            token.write_text(json.dumps(data))
            creds = Mock(valid=False, refresh_token='synthetic', granted_scopes=list(auth.SCOPES))
            creds.to_json.return_value = json.dumps(data)
            load.return_value = creds
            self.assertIs(auth.load_credentials(token), creds)
            creds.refresh.assert_called_once()
            self.assertEqual(json.loads(token.read_text()), data)
            flow.assert_not_called()

    def test_read_errors_do_not_disclose_provider_or_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp)/'config.json'; config.write_text('{}')
            with patch.object(auth, 'load_credentials', side_effect=RuntimeError('secret-provider-response')), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(auth.main(['read', '--config', str(config)]), 1)
            self.assertNotIn('secret-provider-response', out.getvalue())
            self.assertFalse(json.loads(out.getvalue())['ok'])

    def test_read_passes_token_only_to_api_and_never_requests_consent(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp)/'config.json'; config.write_text('{"groups": {"甲班": {}}}', encoding='utf-8')
            result = {'ok': True, 'read_only': True, 'execution_permitted': False,
                      'pagination_complete': True, 'plans': []}
            with patch.object(auth, 'load_credentials', return_value=Mock(token='synthetic-private-token')), patch.object(auth.reader, 'CalendarAPI') as api, patch.object(auth.reader, 'read_plan', return_value=result) as plan, patch.object(auth.InstalledAppFlow, 'from_client_config') as flow, contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(auth.main(['read', '--config', str(config)]), 0)
            api.assert_called_once_with('synthetic-private-token')
            plan.assert_called_once()
            flow.assert_not_called()
            self.assertEqual(json.loads(out.getvalue())['mode'], 'live')
            self.assertNotIn('synthetic-private-token', out.getvalue())


if __name__ == '__main__':
    unittest.main()
