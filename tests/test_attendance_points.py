"""Club management points apply to missed reply deadlines, including custom deltas."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bot-source'))
from cogs import sign


class AttendancePointsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='clubflow-points-')
        self.path=Path(self.temp.name)/'test.sqlite3'
        p=patch.object(sign,'DB_PATH',str(self.path));p.start();self.addCleanup(p.stop)
        p=patch.object(sign,'send_audited_dm',AsyncMock());p.start();self.addCleanup(p.stop)
        self.cog=object.__new__(sign.Sign)
        self.cog.bot=SimpleNamespace(user=SimpleNamespace(id=99))
        await self.cog._init_tables()
        self.cog._expected_members=AsyncMock(return_value=[SimpleNamespace(id=x) for x in (1,2,3,4)])
        self.cog._fetch_message_for_event=AsyncMock(return_value=(None,None,None))
        self.cog._log_notification=AsyncMock()

    async def asyncTearDown(self):self.temp.cleanup()

    async def close(self, enabled):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO sign_events(event_id,guild_id,channel_id,message_id,title,deadline_ts,record_points,point_delta) VALUES(1,2,11,101,'合成社課',100,?,2)",(enabled,))
            db.executemany('INSERT INTO sign_participants(event_id,user_id,status,reacted_ts) VALUES(1,?,?,?)',
                           [(1,'present',100),(2,'absent',100),(4,'present',101)])
            db.commit()
        event=await self.cog._event_by_id(1)
        await self.cog._close_event(event,closed_by=9)
        await self.cog._close_event(await self.cog._event_by_id(1),closed_by=9)
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('SELECT user_id,delta FROM point_logs ORDER BY user_id').fetchall()

    async def test_two_points_only_for_missing_or_late_response_no_duplicate_on_close(self):
        self.assertEqual(await self.close(True),[(3,2),(4,2)])

    async def test_disabled_points_never_write_point_logs(self):
        self.assertEqual(await self.close(False),[])


if __name__=='__main__':unittest.main()
