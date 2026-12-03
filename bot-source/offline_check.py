"""Exercise real Cogs and SQLite with synthetic Discord objects; no network login."""
import json
from contextlib import closing
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

async def run():
    from bot import Settings, configure_features, ClubFlowBot
    results=[]
    def passed(name):
        results.append({'case':name,'result':'passed'})
        print('PASS '+name,file=sys.stderr,flush=True)
    with tempfile.TemporaryDirectory(prefix='clubflow-offline-') as temp:
        settings=Settings('',1,2,Path(temp))
        manifest={'application_id':1,'guild_id':2,'chat_channel_id':10,
            'attendance_channel_id':11,'forum_channel_id':12,'admin_channel_id':13,
            'audit_channel_id':14,'participant_role_id':20}
        configure_features(settings,manifest)
        async with ClubFlowBot(settings,manifest) as bot:
            await bot.load_features()
            assert set(bot.cogs)=={'Sign','Task','TaskWorkflow','TaskDetect'},set(bot.cogs)
            passed('all_four_cogs_load_without_login')
            with closing(sqlite3.connect(settings.database_path)) as db:
                tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                assert {'club_tasks','sign_events','sign_participants','task_detect_candidates'} <= tables
                columns={r[1] for r in db.execute('PRAGMA table_info(club_task_steps)')}
                assert {'activation_mode','dependencies_json','card_message_id'} <= columns
            passed('fresh_sqlite_schema_initialized')
            await bot.get_cog('TaskWorkflow').db()
            passed('workflow_schema_migration_is_repeatable')
            sign=bot.get_cog('Sign')
            admin=SimpleNamespace(id=101,bot=False,display_name='合成管理員',mention='<@101>',
                                  guild_permissions=discord.Permissions(manage_guild=True))
            member=SimpleNamespace(id=102,bot=False,display_name='合成學員',mention='<@102>',
                                   guild_permissions=discord.Permissions.none())
            outsider=SimpleNamespace(id=103,bot=False,display_name='合成非對象',mention='<@103>',
                                     guild_permissions=discord.Permissions.none())
            role=SimpleNamespace(id=20,members=[member],mention='<@&20>')
            role.permissions=discord.Permissions.none();role.managed=False
            member.add_roles=AsyncMock()
            message=SimpleNamespace(id=1000,edit=AsyncMock())
            channel=MagicMock(spec=discord.TextChannel)
            channel.id=11;channel.send=AsyncMock(return_value=message)
            channel.fetch_message=AsyncMock(return_value=message)
            guild=MagicMock(spec=discord.Guild);guild.id=2
            guild.get_channel.return_value=channel
            guild.get_role.return_value=role
            guild.get_member.side_effect=lambda uid:{101:admin,102:member,103:outsider}.get(uid)
            def interaction(user):
                return SimpleNamespace(user=user,guild=guild,guild_id=2,
                    response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock(),send_modal=AsyncMock(),is_done=lambda:False),
                    followup=SimpleNamespace(send=AsyncMock()))
            # Invoke the actual slash-command callback as a non-admin.
            denied=interaction(member)
            await sign.create_sign.callback(sign,denied,channel,'2099-01-01 20:00',target_user=member)
            assert '管理' in denied.response.send_message.call_args.args[0]
            denied.response.send_modal.assert_not_awaited()
            passed('ordinary_member_cannot_create_attendance')
            task=bot.get_cog('Task');denied_task=interaction(member)
            await task.create_task.callback(task,denied_task)
            assert '管理' in denied_task.response.send_message.call_args.args[0]
            passed('ordinary_member_cannot_create_task')
            with patch.object(bot,'get_guild',return_value=guild):
                payload={'channel_id':11,'deadline_ts':int(time.time())+3600,'target_role_ids':[20],
                         'target_user_id':0,'record_points':False,'point_delta':1,'mention_targets':False,
                         'title':'[TEST] 合成社課','body':'日期：合成日期\n時間：1900-2100\n地點：合成教室',
                         'present_emoji':'⭕','absent_emoji':'❌'}
                created=interaction(admin)
                await sign._create_sign_from_payload(created,payload)
                event=await sign._event_by_id(1)
                assert event and event['title']==payload['title'] and event['status']=='open'
                assert not event['record_points']
                channel.send.assert_awaited_once()
                assert '#1' in created.followup.send.call_args.args[0]
                passed('attendance_create_and_sqlite_readback')
                wrong=interaction(outsider)
                await sign._handle_sign_button(wrong,event_id=1,status='present')
                assert '不在' in wrong.response.send_message.call_args.args[0]
                assert (await sign._response_counts(event))['present']==0
                passed('non_target_member_cannot_respond')
                present=interaction(member)
                await sign._handle_sign_button(present,event_id=1,status='present')
                assert (await sign._response_counts(event))=={'present':1,'absent':0,'missing':0}
                passed('target_member_response_persisted')
                again=interaction(member)
                await sign._handle_sign_button(again,event_id=1,status='absent')
                assert (await sign._response_counts(event))=={'present':0,'absent':1,'missing':0}
                with closing(sqlite3.connect(settings.database_path)) as db:
                    assert db.execute('SELECT COUNT(*) FROM sign_participants WHERE event_id=1').fetchone()[0]==1
                passed('repeat_response_updates_one_record')
                cancelled=interaction(admin)
                await sign.cancel_sign.callback(sign,cancelled,1,'合成測試結束')
                assert (await sign._event_by_id(1))['status']=='cancelled'
                after=interaction(member)
                await sign._handle_sign_button(after,event_id=1,status='present')
                assert '關閉或取消' in after.response.send_message.call_args.args[0]
                passed('cancelled_attendance_rejects_responses')
            cross=interaction(member);cross.guild_id=999
            assert not await bot.tree.interaction_check(cross)
            passed('slash_commands_reject_other_guild')
            role.permissions=discord.Permissions(administrator=True)
            forbidden_join=interaction(member)
            await bot.tree.get_command('clubflow_join').callback(forbidden_join)
            member.add_roles.assert_not_awaited()
            assert '權限已變更' in forbidden_join.response.send_message.call_args.args[0]
            passed('self_join_rejects_privileged_role')
            role.permissions=discord.Permissions.none()
            join=interaction(member)
            await bot.tree.get_command('clubflow_join').callback(join)
            member.add_roles.assert_awaited_once()
            passed('self_join_assigns_only_unprivileged_test_role')
            with patch.object(bot,'get_guild',return_value=guild):
                deferred=interaction(outsider)
                deferred.response.is_done=lambda:True
                self_payload={**payload,'target_role_ids':[],'target_user_id':outsider.id}
                await sign._create_sign_from_payload(deferred,self_payload)
                deferred.response.defer.assert_not_awaited()
                assert (await sign._event_by_id(2))['created_by']==outsider.id
            passed('self_scoped_attendance_accepts_deferred_interaction')
    print(json.dumps({'ok':True,'scope':'offline real Cog and SQLite integration; synthetic Discord network boundary',
        'cases_passed':len(results),'cases':results,'discord_login_performed':False,
        'real_multi_account_test_performed':False,'real_model_call_performed':False},ensure_ascii=True,indent=2))
    return 0

if __name__=='__main__':
    import asyncio
    raise SystemExit(asyncio.run(run()))
