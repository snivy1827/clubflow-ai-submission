"""Read-only Calendar adapter for the isolated ClubFlow competition version.

No Hermes imports, scheduler, browser, Discord client or credential-file writes.
All API calls are GETs; a caller supplies an access token in memory.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

TAIPEI = timezone(timedelta(hours=8), 'Asia/Taipei')
GOOGLE_ROOT = 'https://www.googleapis.com/calendar/v3'
CALENDAR_FIELDS = 'nextPageToken,items(id,summary,timeZone,accessRole,primary)'
EVENT_FIELDS = 'nextPageToken,items(id,summary,start,end,location,status,recurringEventId,originalStartTime)'


class CalendarError(Exception):
    """Safe machine-readable error; never includes a response body or token."""
    def __init__(self, code: str, http_status: int | None = None):
        super().__init__(code)
        self.code, self.http_status = code, http_status


@dataclass(frozen=True)
class CalendarRules:
    query_days: int = 7
    posting_days_before: int = 5
    posting_time: str = '00:00'
    deadline_days_before: int = 1
    deadline_time: str = '20:00'

    @classmethod
    def from_config(cls, config):
        raw = config.get('rules', {}) if isinstance(config, dict) else None
        if not isinstance(raw, dict) or set(raw) - set(cls.__dataclass_fields__):
            raise CalendarError('INVALID_CALENDAR_RULES')
        value = cls(**raw)
        for name, lower, upper in [('query_days', 1, 366), ('posting_days_before', 0, 365),
                                   ('deadline_days_before', 0, 365)]:
            number = getattr(value, name)
            if type(number) is not int or not lower <= number <= upper:
                raise CalendarError('INVALID_CALENDAR_RULES')
        for name in ('posting_time', 'deadline_time'):
            text = getattr(value, name)
            if not isinstance(text, str) or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', text):
                raise CalendarError('INVALID_CALENDAR_RULES')
        if (value.deadline_days_before > value.posting_days_before or
            (value.deadline_days_before == value.posting_days_before and value.deadline_time <= value.posting_time)):
            raise CalendarError('INVALID_CALENDAR_RULES')
        return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise CalendarError('REDIRECT_REFUSED', code)


def instant(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.utcoffset() is None:
            raise ValueError('Offset required')
        return result.astimezone(TAIPEI)
    except (ValueError, TypeError, AttributeError):
        raise CalendarError('INVALID_DATETIME') from None


class CalendarAPI:
    def __init__(self, token: str, *, root: str = GOOGLE_ROOT, fixture: bool = False):
        parsed = urlsplit(root)
        if root != GOOGLE_ROOT:
            if not (fixture and token == 'synthetic-test-token' and parsed.scheme == 'http'
                    and parsed.hostname == '127.0.0.1' and parsed.path == '/calendar/v3'
                    and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment):
                raise CalendarError('UNAPPROVED_API_ORIGIN')
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise CalendarError('INVALID_ACCESS_TOKEN')
        self._token, self._root = token, root
        self._opener = build_opener(NoRedirect())

    def _get(self, path: str, params: dict) -> dict:
        request = Request(self._root + path + '?' + urlencode(params),
                          headers={'Authorization': 'Bearer ' + self._token, 'Accept': 'application/json'},
                          method='GET')
        try:
            with self._opener.open(request, timeout=20) as response:
                if response.status != 200:
                    raise CalendarError('API_HTTP_ERROR', response.status)
                body = response.read(4_000_001)
                if len(body) > 4_000_000:
                    raise CalendarError('API_RESPONSE_TOO_LARGE')
                data = json.loads(body)
        except HTTPError as exc:
            raise CalendarError('API_HTTP_ERROR', exc.code) from None
        except (URLError, TimeoutError, OSError):
            raise CalendarError('API_TRANSPORT_ERROR') from None
        except (ValueError, UnicodeError):
            raise CalendarError('API_INVALID_JSON') from None
        if not isinstance(data, dict) or 'error' in data:
            raise CalendarError('API_INVALID_RESPONSE')
        return data

    def _pages(self, path: str, params: dict) -> tuple[list[dict], int]:
        items, seen = [], set()
        for page in range(1, 1001):
            result = self._get(path, params)
            rows = result.get('items', [])
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise CalendarError('API_INVALID_ITEMS')
            items.extend(rows)
            token = result.get('nextPageToken')
            if token is None or token == '':
                return items, page
            if not isinstance(token, str) or token in seen:
                raise CalendarError('API_PAGINATION_LOOP')
            seen.add(token)
            params = {**params, 'pageToken': token}
        raise CalendarError('API_PAGE_LIMIT')

    def calendars(self) -> tuple[list[dict], int]:
        return self._pages('/users/me/calendarList', {'fields': CALENDAR_FIELDS, 'maxResults': 250})

    def events(self, calendar_id: str, start: datetime, end: datetime) -> tuple[list[dict], int]:
        return self._pages('/calendars/' + quote(calendar_id, safe='') + '/events', {
            'fields': EVENT_FIELDS, 'timeMin': start.isoformat(), 'timeMax': end.isoformat(),
            'singleEvents': 'true', 'orderBy': 'startTime', 'showDeleted': 'false', 'maxResults': 250,
        })


def select_calendar(rows: list[dict], calendar_id: str) -> dict:
    if not isinstance(calendar_id, str) or not calendar_id.strip() or calendar_id == 'primary':
        raise CalendarError('EXPLICIT_CALENDAR_ID_REQUIRED')
    matches = [row for row in rows if row.get('id') == calendar_id]
    if len(matches) != 1:
        raise CalendarError('CALENDAR_NOT_UNIQUE_OR_NOT_FOUND')
    calendar = matches[0]
    if calendar.get('accessRole') not in {'reader', 'writer', 'owner', 'writerWithoutPrivateAccess'}:
        raise CalendarError('CALENDAR_DETAILS_NOT_READABLE')
    if calendar.get('timeZone') != 'Asia/Taipei':
        raise CalendarError('CALENDAR_TIMEZONE_REVIEW_REQUIRED')
    return calendar


def plan_events(events: list[dict], now: datetime, config: dict) -> list[dict]:
    """Plans only. A candidate never authorizes or performs attendance creation."""
    rules = CalendarRules.from_config(config)
    groups = config['groups']
    results, by_id = [], {}
    for event in events:
        event_id = event.get('id')
        if not isinstance(event_id, str) or not event_id:
            raise CalendarError('EVENT_ID_MISSING')
        if event_id in by_id:
            if event != by_id[event_id]:
                raise CalendarError('CONFLICTING_EVENT_VERSIONS')
            continue
        by_id[event_id] = event
        row = {'event_id': event_id, 'title': event.get('summary', ''), 'decision': 'skip_non_class'}
        title = row['title']
        if not isinstance(title, str):
            raise CalendarError('EVENT_INVALID_TITLE')
        if '社課' not in title:
            results.append(row)
            continue
        if event.get('status') != 'confirmed':
            row['decision'] = 'review_event_status'
            results.append(row)
            continue
        # Require an uninterrupted suffix of @groups, as in the original club rule.
        suffix = re.search(r'((?:@[^\s@]+\s*)+)$', title)
        targets = re.findall(r'@([^\s@]+)', suffix.group(1)) if suffix else []
        if not targets or any(group not in groups for group in targets):
            row['decision'] = 'skip_unmapped_group'
            results.append(row)
            continue
        targets = list(dict.fromkeys(targets))
        try:
            begin = instant(event['start']['dateTime'])
            finish = instant(event['end']['dateTime'])
        except (KeyError, TypeError, CalendarError):
            row['decision'] = 'review_event_time'
            results.append(row)
            continue
        if finish <= begin:
            row['decision'] = 'review_event_time'
            results.append(row)
            continue
        original = event.get('originalStartTime')
        if original is not None:
            try:
                original_begin = instant(original['dateTime'])
            except (KeyError, TypeError, CalendarError):
                row['decision'] = 'review_event_time'
                results.append(row)
                continue
            if original_begin != begin:
                row['decision'] = 'review_rescheduled_instance'
                results.append(row)
                continue
        if finish <= now or begin >= now + timedelta(days=rules.query_days):
            row['decision'] = 'skip_outside_query_window'
            results.append(row)
            continue
        opening = datetime.combine(begin.date() - timedelta(days=rules.posting_days_before),
                                   time.fromisoformat(rules.posting_time), TAIPEI)
        deadline = datetime.combine(begin.date() - timedelta(days=rules.deadline_days_before),
                                    time.fromisoformat(rules.deadline_time), TAIPEI)
        raw_location = event.get('location', '')
        if not isinstance(raw_location, str):
            row['decision'] = 'review_location'
            results.append(row)
            continue
        location = config.get('location_aliases', {}).get(raw_location.strip(), raw_location.strip())
        for group in targets:
            effective_location = location or (config.get('multi_group_default_location', '') if len(targets) > 1
                                              else groups[group].get('default_location', ''))
            decision = ('skip_before_opening' if now < opening else 'skip_after_deadline' if now >= deadline
                        else 'candidate_pending_discord_check' if effective_location else 'review_location')
            results.append({**row, 'decision': decision, 'group': group, 'class_date': begin.date().isoformat(),
                            'start': begin.isoformat(), 'end': finish.isoformat(), 'location': effective_location,
                            'opening': opening.isoformat(), 'deadline': deadline.isoformat(),
                            'recurring_event_id': event.get('recurringEventId'),
                            'requires_discord_duplicate_check': True, 'execution_permitted': False})
    # Two calendar entries for the same date/group require review, never two posts.
    buckets: dict[tuple, list] = {}
    for row in results:
        if row['decision'] == 'candidate_pending_discord_check':
            buckets.setdefault((row['class_date'], row['group']), []).append(row)
    for bucket in buckets.values():
        if len(bucket) > 1:
            for row in bucket:
                row['decision'] = 'review_date_group_collision'
    return results


def read_plan(api: CalendarAPI, config: dict, now: datetime) -> dict:
    if now.utcoffset() is None:
        raise CalendarError('NOW_OFFSET_REQUIRED')
    now = now.astimezone(TAIPEI)
    if not isinstance(config, dict) or not isinstance(config.get('groups'), dict) or not config['groups'] or any(
            not isinstance(k, str) or not k or not isinstance(v, dict) for k, v in config['groups'].items()):
        raise CalendarError('INVALID_GROUP_CONFIG')
    rules = CalendarRules.from_config(config)
    calendars, calendar_pages = api.calendars()
    selected = select_calendar(calendars, config.get('calendar_id'))
    events, event_pages = api.events(selected['id'], now, now + timedelta(days=rules.query_days))
    plans = plan_events(events, now, config)
    return {'ok': True, 'read_only': True, 'execution_permitted': False,
            'calendar': {'id': selected['id'], 'timeZone': selected['timeZone'], 'accessRole': selected['accessRole']},
            'query': {'timeMin': now.isoformat(), 'timeMax': (now + timedelta(days=rules.query_days)).isoformat()},
            'rules': {**asdict(rules), 'timezone': 'Asia/Taipei'},
            'calendar_pages': calendar_pages, 'event_pages': event_pages, 'pagination_complete': True,
            'event_count': len({event['id'] for event in events}), 'plans': plans}


def summary(result: dict) -> dict:
    counts: dict[str, int] = {}
    for row in result['plans']:
        counts[row['decision']] = counts.get(row['decision'], 0) + 1
    return {key: result[key] for key in ('ok', 'read_only', 'execution_permitted', 'query', 'rules', 'calendar_pages',
                                       'event_pages', 'pagination_complete', 'event_count')} | {'decisions': counts}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['fixture', 'live'], default='fixture')
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--now', help='Timezone-qualified timestamp; default is current Taipei time')
    parser.add_argument('--summary-only', action='store_true', help='Omit event/calendar IDs and event details')
    args = parser.parse_args(argv)
    try:
        config = json.loads(args.config.read_text(encoding='utf-8-sig'))
        now = instant(args.now) if args.now else datetime.now(TAIPEI)
        if args.mode == 'fixture':
            from fixture_server import fixture_server
            with fixture_server() as fixture:
                result = read_plan(CalendarAPI('synthetic-test-token', root=fixture.root, fixture=True), config, now)
                result['mode'] = 'fixture'
        else:
            token = os.environ.get('CLUBFLOW_CALENDAR_ACCESS_TOKEN', '')
            if not token:
                raise CalendarError('ACCESS_TOKEN_ENV_REQUIRED')
            result = read_plan(CalendarAPI(token), config, now)
            result['mode'] = 'live'
        output = {**summary(result), 'mode': result['mode']} if args.summary_only else result
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except CalendarError as exc:
        print(json.dumps({'ok': False, 'error': exc.code, 'http_status': exc.http_status,
                          'execution_permitted': False}))
    except (OSError, ValueError, TypeError):
        print(json.dumps({'ok': False, 'error': 'INVALID_LOCAL_INPUT', 'execution_permitted': False}))
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
