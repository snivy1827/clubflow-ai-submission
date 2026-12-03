import asyncio
from contextlib import closing
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,MagicMock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bot-source'))
import bot
import reviewer

class ReviewerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='clubflow-reviewer-')
        self.settings=bot.Settings('',1,2,Path(self.temp.name),reviewer_demo=True)
        self.manifest={'chat_channel_id':10,'attendance_channel_id':11,'forum_channel_id':12,
                       'admin_channel_id':13,'audit_channel_id':14,'participant_role_id':20}
        self.app=bot.ClubFlowBot(self.settings,self.manifest)
        self.group=self.app.tree.get_command('try')
        with closing(sqlite3.connect(self.settings.database_path)) as db:
            db.executescript('''CREATE TABLE club_tasks(task_id INTEGER PRIMARY KEY,guild_id INTEGER,
              creator_id INTEGER,assignee_id INTEGER,title TEXT,status TEXT,thread_id INTEGER);
              CREATE TABLE sign_events(event_id INTEGER PRIMARY KEY,guild_id INTEGER,created_by INTEGER,
              title TEXT,status TEXT,deadline_ts INTEGER,closed_by INTEGER,closed_ts INTEGER,close_summary TEXT);
              CREATE TABLE sign_event_targets(event_id INTEGER,target_type TEXT,target_id INTEGER);''')

    async def asyncTearDown(self):
        await self.app.close();self.temp.cleanup()

    def interaction(self,user_id=101,channel_id=10,guild_id=2):
        response=SimpleNamespace(done=False,send_message=AsyncMock(),send_modal=AsyncMock())
        async def defer(**kw):response.done=True
        response.defer=AsyncMock(side_effect=defer);response.is_done=lambda:response.done
        return SimpleNamespace(user=SimpleNamespace(id=user_id),guild_id=guild_id,channel_id=channel_id,
            response=response,followup=SimpleNamespace(send=AsyncMock()))

    async def test_wrong_channel_cannot_create(self):
        i=self.interaction(channel_id=999)
        with patch.object(self.app,'get_cog') as get_cog:
            await self.group.get_command('task').callback(i)
        get_cog.assert_not_called();i.response.send_message.assert_awaited_once()

    async def test_wrong_guild_cannot_create(self):
        i=self.interaction(guild_id=999)
        with patch.object(self.app,'get_cog') as get_cog:
            await self.group.get_command('sign').callback(i)
        get_cog.assert_not_called();i.response.send_message.assert_awaited_once()

    async def test_task_can_target_only_the_caller(self):
        task=SimpleNamespace(create_task_from_values=AsyncMock(return_value=SimpleNamespace(jump_url='synthetic-task')))
        with patch.object(self.app,'get_cog',return_value=task):
            await self.group.get_command('task').callback(self.interaction(user_id=102))
        args=task.create_task_from_values.call_args.kwargs
        self.assertEqual(args['assignee_id'],102);self.assertEqual(args['creator_id'],102)
        self.assertEqual(args['guild_id'],2);self.assertEqual(args['reminder_mode'],'none')

    async def test_existing_own_task_is_reused(self):
        with closing(sqlite3.connect(self.settings.database_path)) as db:
            db.execute('INSERT INTO club_tasks VALUES(1,2,101,101,?,?,77)',(reviewer.DEMO_TASK_TITLE,'pending'));db.commit()
        with patch.object(self.app,'get_cog') as get_cog:
            i=self.interaction();await self.group.get_command('task').callback(i)
        get_cog.assert_not_called();self.assertIn('/77',i.followup.send.call_args.args[0])

    async def test_sign_payload_is_self_only_and_points_disabled(self):
        sign=SimpleNamespace(_create_sign_from_payload=AsyncMock())
        candidate={'class_date':'2099-01-03','start':'2099-01-03T19:00:00+08:00',
            'end':'2099-01-03T21:00:00+08:00','deadline':'2099-01-02T20:00:00+08:00','location':'合成教室'}
        with patch.object(self.app,'get_cog',return_value=sign),patch.object(reviewer,'calendar_candidate',return_value=candidate):
            await self.group.get_command('sign').callback(self.interaction(user_id=102))
        payload=sign._create_sign_from_payload.call_args.args[1]
        self.assertEqual(payload['target_user_id'],102);self.assertEqual(payload['target_role_ids'],[])
        self.assertFalse(payload['record_points']);self.assertFalse(payload['mention_targets'])
        self.assertEqual(payload['channel_id'],11)

    async def test_finish_cannot_cancel_another_users_event(self):
        with closing(sqlite3.connect(self.settings.database_path)) as db:
            db.execute('INSERT INTO sign_events VALUES(1,2,999,?,?,?,0,0,?)',
                (reviewer.DEMO_SIGN_TITLE,'open',int(datetime.now().timestamp())+3600,''))
            db.execute("INSERT INTO sign_event_targets VALUES(1,'user',999)");db.commit()
        i=self.interaction(user_id=101)
        await self.group.get_command('finish').callback(i)
        with closing(sqlite3.connect(self.settings.database_path)) as db:
            self.assertEqual(db.execute('SELECT status FROM sign_events').fetchone()[0],'open')
        self.assertIn('沒有',i.response.send_message.call_args.args[0])

    async def test_google_sign_uses_callers_confirmed_selection(self):
        sign=SimpleNamespace(_create_sign_from_payload=AsyncMock())
        candidate={'class_date':'2099-01-03','start':'2099-01-03T19:00:00+08:00',
            'end':'2099-01-03T21:00:00+08:00','deadline':'2099-01-03T19:00:00+08:00',
            'location':'本人測試教室','event_title':'本人活動','source':'Google Calendar（本人授權）'}
        with patch.object(self.app,'get_cog',return_value=sign), \
                patch.object(self.app.calendar_portal,'selected_candidate',AsyncMock(return_value=candidate)) as read, \
                patch.object(reviewer,'calendar_candidate') as synthetic:
            await self.group.get_command('sign').callback(self.interaction(user_id=102),source='google')
        read.assert_awaited_once_with(102);synthetic.assert_not_called()
        payload=sign._create_sign_from_payload.call_args.args[1]
        self.assertEqual(payload['target_user_id'],102)
        self.assertIn('本人測試教室',payload['body']);self.assertIn('本人活動',payload['body'])

    async def test_unconnected_google_sign_does_not_fall_back_to_synthetic(self):
        sign=SimpleNamespace(_create_sign_from_payload=AsyncMock())
        with patch.object(self.app,'get_cog',return_value=sign),patch.object(reviewer,'calendar_candidate') as synthetic:
            i=self.interaction();await self.group.get_command('sign').callback(i,source='google')
        sign._create_sign_from_payload.assert_not_awaited();synthetic.assert_not_called()
        self.assertIn('尚未連線',i.followup.send.call_args.args[0])

    async def test_feature_is_absent_when_disabled(self):
        other=bot.ClubFlowBot(bot.Settings('',1,2,Path(self.temp.name)),self.manifest)
        self.assertIsNone(other.tree.get_command('try'))
        await other.close()

class CalendarDemoTests(unittest.TestCase):
    def test_demo_calendar_stays_in_future_and_requires_duplicate_check(self):
        result=reviewer.calendar_candidate()
        now=datetime.now(timezone(timedelta(hours=8)))
        self.assertGreater(datetime.fromisoformat(result['deadline']),now)
        self.assertEqual(result['decision'],'candidate_pending_discord_check')
        self.assertFalse(result['execution_permitted'])

if __name__=='__main__':unittest.main()
