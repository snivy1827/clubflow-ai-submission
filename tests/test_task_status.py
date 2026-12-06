"""Regression for real trial: starter text must follow persisted task status."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bot-source'))
import discord
from cogs.task import Task


class TaskStatusTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.message=SimpleNamespace(edit=AsyncMock())
        self.thread=MagicMock(spec=discord.Thread)
        self.thread.fetch_message=AsyncMock(return_value=self.message)
        self.cog=object.__new__(Task)
        self.cog.bot=SimpleNamespace(get_channel=lambda channel_id:self.thread)
        self.current={'thread_id':101,'starter_message_id':102,'task_id':1,'title':'合成任務',
            'assignee_id':201,'creator_id':201,'deadline_ts':4102444800,
            'description':'合成內容','deliverables':'測試成果','status':'completed','reminder_mode':'none'}
        self.cog._task_by_thread=AsyncMock(return_value=self.current)

    async def test_stale_pending_input_renders_current_completed_database_state(self):
        stale={**self.current,'status':'pending'}
        await self.cog._edit_starter_view(stale,None)
        args=self.message.edit.call_args.kwargs
        self.assertIn('**目前狀態**：已完成',args['content'])
        self.assertIn('任務已驗收完成。',args['content'])
        self.assertNotIn('再按「提交完成」',args['content'])
        self.assertIsNone(args['view'])
        self.assertEqual(args['allowed_mentions'].to_dict().get('parse'),[])

    async def test_workflow_content_remains_owned_by_workflow_cog(self):
        self.current['task_type']='workflow'
        await self.cog._edit_starter_view(self.current,None)
        self.message.edit.assert_awaited_once_with(view=None)

    async def test_missing_database_task_does_not_render_stale_state(self):
        self.cog._task_by_thread.return_value=None
        await self.cog._edit_starter_view(self.current,None)
        self.message.edit.assert_not_awaited()

    async def test_pending_review_instructions_do_not_request_another_submission(self):
        self.current['status']='pending_review'
        await self.cog._edit_starter_view(self.current,None)
        content=self.message.edit.call_args.kwargs['content']
        self.assertIn('**目前狀態**：待驗收',content)
        self.assertIn('等待任務建立者或具有「管理伺服器」權限者驗收',content)
        self.assertNotIn('再按「提交完成」',content)


if __name__=='__main__':unittest.main()
