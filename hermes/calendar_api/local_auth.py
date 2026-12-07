"""Explicit local Google consent, then browser-free Calendar API reads.

Credentials belong to this installation's private directory. This helper never
loads a Hermes profile, the bot .env, or credentials from another application.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sys
from time import monotonic

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

import reader

ROOT = Path(__file__).resolve().parents[2]
SCOPES = (
    'https://www.googleapis.com/auth/calendar.calendarlist.readonly',
    'https://www.googleapis.com/auth/calendar.events.readonly',
)


class LocalAuthError(Exception):
    pass


def private_path(value: Path) -> Path:
    path = value.resolve()
    # A directory named private is excluded by the repository .gitignore.
    if 'private' not in path.parent.parts:
        raise LocalAuthError('CREDENTIAL_PATH_MUST_BE_IN_PRIVATE_DIRECTORY')
    return path


def save_credentials(creds, path: Path) -> None:
    path = private_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Reject accidental extra permissions before persisting credentials.
    scopes = set(creds.granted_scopes if creds.granted_scopes is not None else creds.scopes or ())
    if scopes != set(SCOPES):
        raise LocalAuthError('READ_ONLY_SCOPES_REQUIRED')
    temporary = path.with_suffix('.tmp')
    try:
        with temporary.open('w', encoding='utf-8') as output:
            os.chmod(temporary, 0o600)
            output.write(creds.to_json())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_credentials(path: Path):
    path = private_path(path)
    if not path.is_file():
        raise LocalAuthError('LOGIN_REQUIRED_RUN_LOCAL_AUTH_LOGIN')
    data = json.loads(path.read_text(encoding='utf-8'))
    if (set(data.get('scopes', [])) != set(SCOPES)
            or data.get('token_uri') != 'https://oauth2.googleapis.com/token'):
        raise LocalAuthError('INVALID_LOCAL_CREDENTIALS')
    creds = Credentials.from_authorized_user_info(data, scopes=SCOPES)
    if not creds.valid:
        if not creds.refresh_token:
            raise LocalAuthError('LOGIN_REQUIRED_RUN_LOCAL_AUTH_LOGIN')
        try:
            creds.refresh(Request())
        except Exception:
            raise LocalAuthError('GOOGLE_REFRESH_FAILED_LOGIN_AGAIN') from None
        save_credentials(creds, path)
    return creds


def login(client_path: Path, token_path: Path, *, timeout_seconds: int = 600) -> None:
    if type(timeout_seconds) is not int or not 30 <= timeout_seconds <= 1800:
        raise LocalAuthError('LOGIN_TIMEOUT_MUST_BE_30_TO_1800_SECONDS')
    client_path, token_path = private_path(client_path), private_path(token_path)
    if client_path == token_path:
        raise LocalAuthError('CLIENT_AND_TOKEN_FILES_MUST_DIFFER')
    if token_path.exists():
        raise LocalAuthError('TOKEN_FILE_EXISTS_REMOVE_OWN_LOCAL_TOKEN_TO_REAUTHORIZE')
    data = json.loads(client_path.read_text(encoding='utf-8-sig'))
    installed = data.get('installed', {})
    if (not installed.get('client_id')
            or installed.get('auth_uri') != 'https://accounts.google.com/o/oauth2/auth'
            or installed.get('token_uri') != 'https://oauth2.googleapis.com/token'):
        raise LocalAuthError('GOOGLE_DESKTOP_CLIENT_JSON_REQUIRED')
    flow = InstalledAppFlow.from_client_config(data, scopes=SCOPES, autogenerate_code_verifier=True)
    # Suppress callback URLs/codes in the local HTTP server and library logs.
    logging.getLogger('google_auth_oauthlib.flow').setLevel(logging.ERROR)
    started = monotonic()
    try:
        creds = flow.run_local_server(
            host='127.0.0.1', port=0, open_browser=True, timeout_seconds=timeout_seconds,
            authorization_prompt_message='請在開啟的瀏覽器完成 Google 日曆唯讀授權。',
            success_message='ClubFlow 本機授權完成，可以關閉此頁。',
            access_type='offline', prompt='consent', include_granted_scopes='false',
        )
    except Exception:
        if monotonic() - started >= timeout_seconds:
            raise LocalAuthError('GOOGLE_LOGIN_TIMED_OUT_RUN_LOGIN_AGAIN') from None
        raise
    save_credentials(creds, token_path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    signin = sub.add_parser('login', help='Explicit browser consent for your own Desktop OAuth client')
    signin.add_argument('--client', type=Path, default=ROOT/'private/google-desktop-client.json')
    signin.add_argument('--token-file', type=Path, default=ROOT/'private/google-calendar-token.json')
    signin.add_argument('--timeout-seconds', type=int, default=600,
                        help='Local consent wait: 30 to 1800 seconds (default: 600)')
    read = sub.add_parser('read', help='Read via API; never opens a browser')
    read.add_argument('--token-file', type=Path, default=ROOT/'private/google-calendar-token.json')
    read.add_argument('--config', type=Path, required=True)
    read.add_argument('--now')
    read.add_argument('--summary-only', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.action == 'login':
            login(args.client, args.token_file, timeout_seconds=args.timeout_seconds)
            print(json.dumps({'ok': True, 'read_only': True, 'local_credentials_saved': True}))
            return 0
        config = json.loads(args.config.read_text(encoding='utf-8-sig'))
        now = reader.instant(args.now) if args.now else datetime.now(reader.TAIPEI)
        creds = load_credentials(args.token_file)
        result = reader.read_plan(reader.CalendarAPI(creds.token), config, now)
        result['mode'] = 'live'
        output = {**reader.summary(result), 'mode': 'live'} if args.summary_only else result
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except LocalAuthError as exc:
        code = str(exc)
    except reader.CalendarError as exc:
        code = exc.code
    except Exception:
        # OAuth exceptions may contain codes or provider response bodies.
        code = 'LOCAL_CALENDAR_FAILED_CHECK_FILES_OR_LOGIN_AGAIN'
    print(json.dumps({'ok': False, 'error': code, 'execution_permitted': False}))
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
