"""Exercise real approval/rejection handlers and isolated SQLite, without Discord login."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bot-source'))
import bot
import discord
from cogs import task, task_workflow
from review_policy import ReviewPolicy


def member(uid, *, admin=False, roles=()):
    return SimpleNamespace(id=uid,display_name='合成成員',mention=f'<@{uid}>',
        guild_permissions=discord.Permissions(manage_guild=admin),
        roles=[SimpleNamespace(id=r) for r in roles])


class ReviewConfigurationTests(unittest.TestCase):
    def test_explicit_file_loads_custom_policy_and_preserves_other_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'.env'
            path.write_text('DISCORD_APPLICATION_ID=1\nGUILD_ID=2\nTASK_REVIEW_POLICY=creator_or_role\nTASK_REVIEW_ROLE_IDS=30, 31\n')
            with patch.dict(bot.os.environ,{'WORKFLOW_REVIEW_POLICY':'creator_or_admin'}):
                settings=bot.read_settings(path,token_required=False)
            self.assertEqual(settings.task_review,ReviewPolicy('creator_or_role',(30,31)))
            self.assertEqual(settings.workflow_review,ReviewPolicy('creator'))

    def test_invalid_permissions_fail_before_login(self):
        for text in ['TASK_REVIEW_POLICY=everyone','WORKFLOW_REVIEW_POLICY=creator_or_role',
                     'TASK_REVIEW_ROLE_IDS=0','TASK_REVIEW_ROLE_IDS=30,','TASK_REVIEW_ROLE_IDS=abc']:
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                path=Path(tmp)/'.env'
                path.write_text('DISCORD_APPLICATION_ID=1\nGUILD_ID=2\n'+text+'\n')
                with self.assertRaises(bot.ConfigurationError): bot.read_settings(path,token_required=False)


class ReviewHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='clubflow-policy-')
        self.path=Path(self.temp.name)/'test.sqlite3'
        for module in (task,task_workflow):
            p=patch.object(module,'DB_PATH',str(self.path));p.start();self.addCleanup(p.stop)
        self.settings=bot.Settings('',1,2,Path(self.temp.name))
        self.app=SimpleNamespace(settings=self.settings,get_user=lambda uid:member(uid))
        self.task=object.__new__(task.Task);self.task.bot=self.app
        await self.task._init_tables()
        self.task._set_status_tag=AsyncMock();self.task._edit_starter_view=AsyncMock()
        self.workflow=object.__new__(task_workflow.TaskWorkflow);self.workflow.bot=self.app
        await self.workflow.db()
        for name in ('public','sync','activate_ready','sync_outer_status_tag'):
            setattr(self.workflow,name,AsyncMock())
        self.workflow.public.return_value=SimpleNamespace(id=303)
        for module in (task,task_workflow):
            p=patch.object(module,'send_audited_dm',AsyncMock());p.start();self.addCleanup(p.stop)

    async def asyncTearDown(self): self.temp.cleanup()

    def interaction(self, actor):
        thread=MagicMock(spec=discord.Thread);thread.id=101;thread.jump_url='https://example.invalid/synthetic'
        return SimpleNamespace(user=actor,channel=thread,
            message=SimpleNamespace(id=202,edit=AsyncMock()),response=SimpleNamespace(send_message=AsyncMock()))

    def reset(self, workflow):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('DELETE FROM club_task_steps');db.execute('DELETE FROM club_tasks')
            db.execute('INSERT INTO club_tasks(task_id,guild_id,forum_channel_id,thread_id,title,assignee_id,creator_id,deadline_ts,status,task_type) VALUES(1,2,12,101,?,20,10,4102444800,?,?)',
                ('合成任務','in_progress' if workflow else 'pending_review','workflow' if workflow else 'single'))
            if workflow:
                db.execute("INSERT INTO club_task_steps(step_id,task_id,step_order,title,assignee_id,status,card_message_id,accepted_ts) VALUES(1,1,1,'合成步驟',20,'pending_review',202,1)")
            db.commit()

    async def test_policies_control_both_approve_and_return_in_both_modules(self):
        actors=[member(10),member(20),member(21,admin=True),member(22,roles=(30,)),member(23,roles=(31,))]
        cases=[(ReviewPolicy('creator'),{10}),
               (ReviewPolicy('creator_or_admin'),{10,21}),
               (ReviewPolicy('creator_or_role',(30,)),{10,22})]
        for workflow in (False,True):
            for policy,allowed in cases:
                setattr(self.settings,'workflow_review' if workflow else 'task_review',policy)
                for action in ('approve','reject'):
                    for actor in actors:
                        with self.subTest(workflow=workflow,mode=policy.mode,action=action,actor=actor.id):
                            self.reset(workflow);interaction=self.interaction(actor)
                            if workflow:
                                if action=='approve':await self.workflow.approve_card(interaction)
                                else:await self.workflow.reject_card(interaction,101,202,'合成退回原因')
                            else:
                                if action=='approve':await self.task.approve_task(interaction)
                                else:await self.task.reject_task(interaction,101,'合成退回原因')
                            table='club_task_steps' if workflow else 'club_tasks'
                            with closing(sqlite3.connect(self.path)) as db:
                                status,reviewed=db.execute(f'SELECT status,reviewed_by FROM {table}').fetchone()
                            self.assertEqual(status,('completed' if action=='approve' else 'rejected') if actor.id in allowed else 'pending_review')
                            self.assertEqual(reviewed,actor.id if actor.id in allowed else 0)
                            if actor.id not in allowed:
                                self.assertIn('依目前驗收規則',interaction.response.send_message.call_args.args[0])


if __name__=='__main__':unittest.main()
