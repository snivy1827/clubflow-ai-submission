from pathlib import Path
import json
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bot-source'))
import bot

class ConfigurationTests(unittest.TestCase):
    def test_config_does_not_use_ambient_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'.env';p.write_text('DISCORD_APPLICATION_ID=1\nGUILD_ID=2\n')
            with unittest.mock.patch.dict(bot.os.environ,{'DISCORD_TOKEN':'ambient-production-value'}):
                with self.assertRaises(bot.ConfigurationError):bot.read_settings(p)

    def test_bad_or_missing_ids_fail_before_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'.env';p.write_text('DISCORD_TOKEN=synthetic\nGUILD_ID=2\n')
            with self.assertRaises(bot.ConfigurationError):bot.read_settings(p)

    def test_ai_requires_explicit_provider_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'.env';p.write_text('DISCORD_APPLICATION_ID=1\nGUILD_ID=2\nTASK_DETECT_AI_ENABLED=true\n')
            with self.assertRaises(bot.ConfigurationError):bot.read_settings(p,token_required=False)

    def test_wrong_server_manifest_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=bot.Settings('',1,2,Path(tmp))
            s.manifest_path.write_text(json.dumps({'application_id':1,'guild_id':3}))
            with self.assertRaises(bot.ConfigurationError):bot.read_manifest(s)

    def test_invite_scoped_to_selected_guild_without_administrator(self):
        from urllib.parse import urlsplit,parse_qs
        query=parse_qs(urlsplit(bot.invite_url(bot.Settings('',1,2,Path('private')))).query)
        self.assertEqual(query['guild_id'],['2'])
        self.assertEqual(query['disable_guild_select'],['true'])
        permissions=bot.discord.Permissions(int(query['permissions'][0]))
        self.assertFalse(permissions.administrator)
        self.assertTrue(permissions.manage_channels)

class IdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_mismatch_stops_before_server_access(self):
        client=SimpleNamespace(application_info=AsyncMock(return_value=SimpleNamespace(id=999)),fetch_guild=AsyncMock())
        with self.assertRaises(bot.ConfigurationError):
            await bot.provision_server(client,bot.Settings('synthetic',1,2,Path('private')))
        client.fetch_guild.assert_not_awaited()

if __name__=='__main__':unittest.main()
