"""Custom times use the same API query and planning boundaries."""
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from fixture_server import fixture_server
from reader import CalendarAPI, CalendarError, instant, plan_events, read_plan
from test_reader import CONFIG, NOW, event

CUSTOM = json.loads((Path(__file__).parent/'config.custom.example.json').read_text(encoding='utf-8'))


class CustomCalendarRulesTests(unittest.TestCase):
    def test_old_configs_without_rules_preserve_default_results(self):
        old = {k:v for k,v in CONFIG.items() if k != 'rules'}
        self.assertEqual(plan_events([event()], NOW, old), plan_events([event()], NOW, CONFIG))

    def test_custom_opening_and_deadline_are_inclusive_and_exclusive(self):
        for stamp, decision in [('2026-12-03T09:29:59+08:00','skip_before_opening'),
                                ('2026-12-03T09:30:00+08:00','candidate_pending_discord_check'),
                                ('2026-12-06T11:59:59+08:00','candidate_pending_discord_check'),
                                ('2026-12-06T12:00:00+08:00','skip_after_deadline')]:
            with self.subTest(stamp=stamp):
                row = plan_events([event()], instant(stamp), CUSTOM)[0]
                self.assertEqual(row['decision'], decision)
                self.assertEqual(row['opening'], '2026-12-03T09:30:00+08:00')
                self.assertEqual(row['deadline'], '2026-12-06T12:00:00+08:00')

    def test_custom_window_reaches_http_request_and_output(self):
        with fixture_server() as server:
            result = read_plan(CalendarAPI('synthetic-test-token',root=server.root,fixture=True), CUSTOM, NOW)
        end = '2026-12-15T09:00:00+08:00'
        self.assertEqual(result['query']['timeMax'], end)
        self.assertEqual(result['rules']['query_days'], 14)
        self.assertTrue(all(c['query']['timeMax'] == [end] for c in server.calls if c['path'].endswith('/events')))

    def test_query_window_change_also_changes_event_selection(self):
        later = event(start={'dateTime':'2026-12-10T19:00:00+08:00'},end={'dateTime':'2026-12-10T21:00:00+08:00'})
        self.assertEqual(plan_events([later],NOW,CONFIG)[0]['decision'],'skip_outside_query_window')
        self.assertEqual(plan_events([later],NOW,CUSTOM)[0]['decision'],'skip_before_opening')

    def test_custom_dates_roll_across_year_and_month(self):
        later = event(start={'dateTime':'2027-01-02T19:00:00+08:00'},end={'dateTime':'2027-01-02T21:00:00+08:00'})
        row = plan_events([later],instant('2026-12-30T09:30:00+08:00'),CUSTOM)[0]
        self.assertEqual(row['opening'],'2026-12-30T09:30:00+08:00')
        self.assertEqual(row['deadline'],'2027-01-02T12:00:00+08:00')

    def test_invalid_rules_stop_before_api_calls(self):
        for rules in [None, [], {'query_days':True}, {'query_days':0}, {'query_days':367},
                      {'deadline_time':'24:00'}, {'posting_time':'9:30'}, {'deadline_time':None},
                      {'posting_days_before':-1}, {'deadline_days_before':6},
                      {'posting_days_before':1,'posting_time':'20:00'}, {'query_day':14}]:
            with self.subTest(rules=rules):
                api = Mock()
                with self.assertRaisesRegex(CalendarError,'INVALID_CALENDAR_RULES'):
                    read_plan(api,{**CONFIG,'rules':rules},NOW)
                api.calendars.assert_not_called()


if __name__=='__main__': unittest.main()
