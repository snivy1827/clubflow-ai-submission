"""Behavior and loopback HTTP tests; all data and authorization are synthetic."""
import copy
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from fixture_server import fixture_server
from reader import CalendarAPI, CalendarError, instant, main, plan_events, read_plan, select_calendar, summary

HERE = Path(__file__).parent
CONFIG = json.loads((HERE / 'config.example.json').read_text(encoding='utf-8'))
PAYLOAD = json.loads((HERE / 'fixtures/calendar.json').read_text(encoding='utf-8'))
NOW = instant('2026-12-01T09:00:00+08:00')


def event(**changes):
    value = copy.deepcopy(PAYLOAD['events']['']['items'][0])
    value.update(changes)
    return value


class CalendarHTTPTests(unittest.TestCase):
    def test_full_http_pipeline_reads_both_pages_without_personal_events(self):
        with fixture_server() as server:
            result = read_plan(CalendarAPI('synthetic-test-token', root=server.root, fixture=True), CONFIG, NOW)
            calls = server.calls
        self.assertEqual((result['calendar_pages'], result['event_pages'], result['event_count']), (2, 2, 3))
        self.assertEqual([p['decision'] for p in result['plans']],
                         ['candidate_pending_discord_check', 'skip_non_class', 'skip_before_opening'])
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(c['method'] == 'GET' for c in calls))
        event_calls = [c for c in calls if c['path'].endswith('/events')]
        self.assertTrue(all('synthetic-personal-calendar' not in c['path'] for c in event_calls))
        for call in event_calls:
            self.assertEqual(call['query']['singleEvents'], ['true'])
            self.assertEqual(call['query']['orderBy'], ['startTime'])
            self.assertEqual(call['query']['showDeleted'], ['false'])
            self.assertEqual(call['query']['timeMax'], ['2026-12-08T09:00:00+08:00'])
        self.assertTrue(all(p.get('execution_permitted', False) is False for p in result['plans']))
        self.assertTrue(result['plans'][0]['requires_discord_duplicate_check'])

    def test_empty_page_with_next_token_is_not_end_of_data(self):
        payload = copy.deepcopy(PAYLOAD)
        payload['events']['']['items'] = []
        with fixture_server(payload) as server:
            result = read_plan(CalendarAPI('synthetic-test-token', root=server.root, fixture=True), CONFIG, NOW)
        self.assertEqual(result['event_count'], 1)
        self.assertEqual(result['event_pages'], 2)

    def test_empty_calendar_success_has_no_candidates(self):
        payload = copy.deepcopy(PAYLOAD)
        payload['events'] = {'': {'items': []}}
        with fixture_server(payload) as server:
            result = read_plan(CalendarAPI('synthetic-test-token', root=server.root, fixture=True), CONFIG, NOW)
        self.assertTrue(result['ok'])
        self.assertEqual(result['plans'], [])

    def test_failure_after_first_event_page_never_returns_partial_plan(self):
        class FailingAPI(CalendarAPI):
            def _get(self, path, params):
                if path.endswith('/events') and 'pageToken' in params:
                    raise CalendarError('API_HTTP_ERROR', 403)
                return super()._get(path, params)
        with fixture_server() as server:
            with self.assertRaisesRegex(CalendarError, 'API_HTTP_ERROR'):
                read_plan(FailingAPI('synthetic-test-token', root=server.root, fixture=True), CONFIG, NOW)

    def test_http_failures_remain_failures_not_empty_results(self):
        for status in (401, 403, 429, 500):
            with self.subTest(status=status):
                payload = copy.deepcopy(PAYLOAD)
                payload['event_status'] = status
                with fixture_server(payload) as server:
                    with self.assertRaises(CalendarError) as caught:
                        read_plan(CalendarAPI('synthetic-test-token', root=server.root, fixture=True), CONFIG, NOW)
                self.assertEqual(caught.exception.http_status, status)

    def test_repeated_pagination_token_is_a_failure(self):
        payload = copy.deepcopy(PAYLOAD)
        payload['events']['event-page-2']['nextPageToken'] = 'event-page-2'
        with fixture_server(payload) as server:
            with self.assertRaisesRegex(CalendarError, 'API_PAGINATION_LOOP'):
                read_plan(CalendarAPI('synthetic-test-token', root=server.root, fixture=True), CONFIG, NOW)

    def test_live_token_cannot_be_sent_to_fixture_or_arbitrary_origin(self):
        for root, fixture in [('https://example.invalid/calendar/v3', False),
                              ('http://127.0.0.1:1234/calendar/v3', True)]:
            with self.subTest(root=root), self.assertRaisesRegex(CalendarError, 'UNAPPROVED_API_ORIGIN'):
                CalendarAPI('pretend-real-token', root=root, fixture=fixture)

    def test_redirect_cannot_forward_a_bearer(self):
        from reader import NoRedirect
        with self.assertRaisesRegex(CalendarError, 'REDIRECT_REFUSED'):
            NoRedirect().redirect_request(None, None, 302, '', {}, 'https://example.invalid')

    def test_cli_default_is_fixture_even_if_live_token_exists(self):
        with patch.dict(os.environ, {'CLUBFLOW_CALENDAR_ACCESS_TOKEN': 'never-send-this'}):
            with patch('sys.stdout', new_callable=io.StringIO) as stdout:
                code = main(['--config', str(HERE/'config.example.json'), '--now', NOW.isoformat(), '--summary-only'])
        self.assertEqual(code, 0)
        output = json.loads(stdout.getvalue())
        self.assertEqual(output['mode'], 'fixture')
        self.assertNotIn('calendar', output)
        self.assertNotIn('plans', output)
        self.assertNotIn('never-send-this', stdout.getvalue())

    def test_live_missing_auth_returns_nonzero_safe_error(self):
        with patch.dict(os.environ, {}, clear=True), patch('sys.stdout', new_callable=io.StringIO) as stdout:
            code = main(['--mode', 'live', '--config', str(HERE/'config.example.json')])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stdout.getvalue())['error'], 'ACCESS_TOKEN_ENV_REQUIRED')


class SelectionAndRuleTests(unittest.TestCase):
    def test_primary_and_missing_or_unreadable_calendars_are_rejected(self):
        rows = PAYLOAD['calendars']['calendar-page-2']['items']
        for target, expected in [('primary', 'EXPLICIT_CALENDAR_ID_REQUIRED'),
                                 ('missing', 'CALENDAR_NOT_UNIQUE_OR_NOT_FOUND')]:
            with self.subTest(target=target), self.assertRaisesRegex(CalendarError, expected):
                select_calendar(rows, target)
        for changes, expected in [({'accessRole':'freeBusyReader'}, 'CALENDAR_DETAILS_NOT_READABLE'),
                                  ({'timeZone':'UTC'}, 'CALENDAR_TIMEZONE_REVIEW_REQUIRED')]:
            with self.subTest(changes=changes), self.assertRaisesRegex(CalendarError, expected):
                select_calendar([{**rows[0], **changes}], 'synthetic-club-calendar')

    def test_opening_and_deadline_boundaries(self):
        for now, decision in [('2026-11-30T23:59:59+08:00','skip_before_opening'),
                               ('2026-12-01T00:00:00+08:00','candidate_pending_discord_check'),
                               ('2026-12-05T19:59:59+08:00','candidate_pending_discord_check'),
                               ('2026-12-05T20:00:00+08:00','skip_after_deadline')]:
            with self.subTest(now=now):
                self.assertEqual(plan_events([event()], instant(now), CONFIG)[0]['decision'], decision)

    def test_month_and_year_rollover_use_calendar_days(self):
        e = event(start={'dateTime':'2027-01-02T19:00:00+08:00'}, end={'dateTime':'2027-01-02T21:00:00+08:00'})
        row = plan_events([e], instant('2026-12-28T09:00:00+08:00'), CONFIG)[0]
        self.assertEqual(row['opening'], '2026-12-28T00:00:00+08:00')
        self.assertEqual(row['deadline'], '2027-01-01T20:00:00+08:00')

    def test_utc_times_are_converted_before_date_and_deadline(self):
        e=event(start={'dateTime':'2026-12-05T16:30:00Z'},end={'dateTime':'2026-12-05T18:30:00Z'})
        row=plan_events([e], NOW, CONFIG)[0]
        self.assertEqual(row['class_date'], '2026-12-06')
        self.assertEqual(row['deadline'], '2026-12-05T20:00:00+08:00')

    def test_groups_must_be_exact_suffix_not_substrings(self):
        for title in ('社課 @甲班長', '社課 @甲班 備註', '社課 @丙班', '社課 @甲班 @丙班', '社課'):
            with self.subTest(title=title):
                self.assertEqual(plan_events([event(summary=title)], NOW, CONFIG)[0]['decision'], 'skip_unmapped_group')

    def test_multiple_groups_and_explicit_location_fallback(self):
        rows=plan_events([event(summary='社課 @甲班 @乙班', location='')], NOW, CONFIG)
        self.assertEqual([row['group'] for row in rows], ['甲班','乙班'])
        self.assertEqual([row['location'] for row in rows], ['0516','0516'])
        self.assertEqual(plan_events([event(summary='社課 @乙班',location='')],NOW,CONFIG)[0]['location'],'社辦')

    def test_missing_location_without_fallback_requires_review(self):
        cfg={**CONFIG,'groups':{'甲班':{}}}
        self.assertEqual(plan_events([event(location='')],NOW,cfg)[0]['decision'],'review_location')

    def test_all_day_missing_naive_and_reversed_time_require_review(self):
        variants=[{'start':{'date':'2026-12-06'},'end':{'date':'2026-12-07'}},
                  {'start':{}}, {'start':{'dateTime':'2026-12-06T19:00:00'}},
                  {'end':{'dateTime':'2026-12-06T18:00:00+08:00'}}]
        for changes in variants:
            with self.subTest(changes=changes):
                self.assertEqual(plan_events([event(**changes)],NOW,CONFIG)[0]['decision'],'review_event_time')

    def test_cancelled_and_tentative_classes_require_review(self):
        for status in ('cancelled','tentative',None):
            with self.subTest(status=status):
                self.assertEqual(plan_events([event(status=status)],NOW,CONFIG)[0]['decision'],'review_event_status')

    def test_recurrence_instances_keep_individual_identity(self):
        e2=copy.deepcopy(PAYLOAD['events']['event-page-2']['items'][0])
        rows=plan_events([event(),e2],NOW,CONFIG)
        self.assertEqual(len(rows),2)
        self.assertNotEqual(rows[0]['event_id'],rows[1]['event_id'])
        self.assertEqual(rows[0]['recurring_event_id'],rows[1]['recurring_event_id'])

    def test_moved_recurring_instance_requires_review(self):
        unchanged=event(originalStartTime={'dateTime':'2026-12-06T11:00:00Z'})
        moved=event(originalStartTime={'dateTime':'2026-12-05T19:00:00+08:00'})
        self.assertEqual(plan_events([unchanged],NOW,CONFIG)[0]['decision'],'candidate_pending_discord_check')
        self.assertEqual(plan_events([moved],NOW,CONFIG)[0]['decision'],'review_rescheduled_instance')

    def test_duplicate_page_item_is_collapsed_but_conflicts_stop_processing(self):
        self.assertEqual(len(plan_events([event(),event()],NOW,CONFIG)),1)
        with self.assertRaisesRegex(CalendarError,'CONFLICTING_EVENT_VERSIONS'):
            plan_events([event(),event(location='另一教室')],NOW,CONFIG)

    def test_same_date_group_in_different_events_needs_review(self):
        rows=plan_events([event(),event(id='second-id')],NOW,CONFIG)
        self.assertTrue(all(row['decision']=='review_date_group_collision' for row in rows))

    def test_half_open_query_window_excludes_end_boundary(self):
        e=event(start={'dateTime':'2026-12-08T09:00:00+08:00'},end={'dateTime':'2026-12-08T11:00:00+08:00'})
        self.assertEqual(plan_events([e],NOW,CONFIG)[0]['decision'],'skip_outside_query_window')


if __name__ == '__main__':
    unittest.main(verbosity=2)
