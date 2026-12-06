"""Optional, self-scoped reviewer commands for a dedicated sandbox guild."""
import asyncio
from datetime import datetime, timedelta
import importlib.util
import json
from pathlib import Path
import time
import sys

import aiosqlite
import discord
from discord import app_commands
from calendar_portal import ConsentError

DEMO_SIGN_TITLE='[DEMO] 我的社課簽到'
DEMO_TASK_TITLE='[DEMO] 我的第一個社團任務'

def calendar_candidate():
    """Run the real reader against loopback fixtures shifted to today's date."""
    root=Path(__file__).resolve().parent.parent/'hermes/calendar_api'
    def module(name,path):
        spec=importlib.util.spec_from_file_location(name,path)
        value=importlib.util.module_from_spec(spec);sys.modules[name]=value;spec.loader.exec_module(value)
        return value
    reader=module('reviewer_calendar_reader',root/'reader.py')
    fixture=module('reviewer_calendar_fixture',root/'fixture_server.py')
    payload=json.loads((root/'fixtures/calendar.json').read_text(encoding='utf-8'))
    config=json.loads((root/'config.example.json').read_text(encoding='utf-8'))
    now=datetime.now(reader.TAIPEI).replace(microsecond=0)
    shift=timedelta(days=(now.date()-reader.instant(payload['reference_time']).date()).days)
    for page in payload['events'].values():
        for event in page.get('items',[]):
            for key in ('start','end','originalStartTime'):
                if 'dateTime' in event.get(key,{}):
                    event[key]['dateTime']=(reader.instant(event[key]['dateTime'])+shift).isoformat()
    with fixture.fixture_server(payload) as server:
        result=reader.read_plan(reader.CalendarAPI('synthetic-test-token',root=server.root,fixture=True),config,now)
    candidates=[r for r in result['plans'] if r['decision']=='candidate_pending_discord_check']
    if len(candidates)!=1:
        raise RuntimeError('Synthetic calendar did not produce exactly one candidate')
    return candidates[0]

def register(bot):
    group=app_commands.Group(name='try',description='ClubFlow 試玩；只建立自己的簽到與任務')
    locks={}
    def lock(user_id,kind):return locks.setdefault((int(user_id),kind),asyncio.Lock())
    async def allowed(interaction):
        if (not bot.settings.reviewer_demo or interaction.guild_id!=bot.settings.guild_id
                or interaction.channel_id!=bot.manifest['chat_channel_id']):
            await interaction.response.send_message('請在本測試伺服器的 #clubflow-chat 使用試玩指令。',ephemeral=True)
            return False
        return True
    async def own_sign(user_id):
        async with aiosqlite.connect(bot.settings.database_path) as db:
            cursor=await db.execute('''SELECT e.event_id FROM sign_events e
                JOIN sign_event_targets t ON e.event_id=t.event_id
                WHERE e.guild_id=? AND e.created_by=? AND e.title=? AND e.status='open'
                  AND e.deadline_ts>? AND t.target_type='user' AND t.target_id=?
                ORDER BY e.event_id DESC LIMIT 1''',
                (bot.settings.guild_id,user_id,DEMO_SIGN_TITLE,int(time.time()),user_id))
            row=await cursor.fetchone()
        return await bot.get_cog('Sign')._event_by_id(row[0]) if row else None

    @group.command(name='help',description='查看不需要管理員權限的試玩步驟')
    async def help_command(interaction: discord.Interaction):
        if not await allowed(interaction):return
        await interaction.response.send_message(
            '**ClubFlow 試玩**\n1. `/try connect_calendar`：授權自己的 Google，選擇日曆及活動。\n'
            '2. `/try sign source:google`：以已確認活動建立只指定本人的簽到。\n'
            '不授權也可用 `/try calendar`、`/try sign` 體驗合成活動。\n'
            '3. `/try task`：建立由你負責的任務，依貼文按鈕確認、提交及驗收。\n'
            '4. `/try finish`：結束你自己的試玩簽到。\n'
            '不需管理員權限、金鑰或安裝。任務及未回覆簽到可能私訊本人。\n'
            '`/try disconnect_calendar`：清除本次 Google 連線。',ephemeral=True)

    @group.command(name='connect_calendar',description='以網頁授權自己的 Google 日曆唯讀存取')
    @app_commands.checks.cooldown(1,15,key=lambda i:(i.guild_id,i.user.id))
    async def connect_calendar(interaction: discord.Interaction):
        if not await allowed(interaction):return
        try:
            link=bot.calendar_portal.issue_link(interaction.user.id)
            text=f'[授權自己的 Google 並選擇活動]({link})\n連結五分鐘內有效、限本人使用，請勿轉傳。'
        except ConsentError as exc:
            text=str(exc)
        await interaction.response.send_message(text,ephemeral=True)

    @group.command(name='disconnect_calendar',description='清除自己的日曆連線與未發佈活動選擇')
    async def disconnect_calendar(interaction: discord.Interaction):
        if not await allowed(interaction):return
        bot.calendar_portal.disconnect(interaction.user.id)
        await interaction.response.send_message('已清除本程式保存的連線與活動選擇。已張貼的簽到需用 /try finish 結束。'
            '如要撤回 Google 帳戶授權，請到 https://myaccount.google.com/connections 移除此應用。',ephemeral=True)

    @group.command(name='calendar',description='讀取合成 Calendar API 示範，不存取私人日曆')
    @app_commands.checks.cooldown(1,15,key=lambda i:(i.guild_id,i.user.id))
    async def calendar_command(interaction: discord.Interaction):
        if not await allowed(interaction):return
        await interaction.response.defer(ephemeral=True)
        candidate=await asyncio.to_thread(calendar_candidate)
        await interaction.followup.send(
            f"**合成 Calendar API 候選**\n日期：{candidate['class_date']}\n"
            f"時間：{candidate['start'][11:16]}–{candidate['end'][11:16]}\n"
            f"地點：{candidate['location']}\n截止：{candidate['deadline'][:16]}（台灣時間）\n"
            '此示範使用本機合成 API，不存取你的 Google 帳號。',ephemeral=True)

    @group.command(name='sign',description='以自己的 Google 活動或合成資料建立本人簽到，不記點')
    @app_commands.choices(source=[app_commands.Choice(name='合成活動',value='synthetic'),
                                 app_commands.Choice(name='我的 Google 活動',value='google')])
    @app_commands.checks.cooldown(1,15,key=lambda i:(i.guild_id,i.user.id))
    async def sign_command(interaction: discord.Interaction,source: str='synthetic'):
        if not await allowed(interaction):return
        async with lock(interaction.user.id,'sign'):
            previous=await own_sign(interaction.user.id)
            if previous:
                return await interaction.response.send_message(
                    '你已有一筆試玩簽到：'+f"https://discord.com/channels/{previous['guild_id']}/{previous['channel_id']}/{previous['message_id']}",ephemeral=True)
            # Read fixtures before the source create method defers this interaction.
            await interaction.response.defer(ephemeral=True)
            if source=='google':
                try:
                    candidate=await bot.calendar_portal.selected_candidate(interaction.user.id)
                except ConsentError as exc:
                    return await interaction.followup.send(str(exc),ephemeral=True)
            elif source=='synthetic':
                candidate=await asyncio.to_thread(calendar_candidate)
            else:
                return await interaction.followup.send('請選擇有效的活動來源。',ephemeral=True)
            payload={'channel_id':bot.manifest['attendance_channel_id'],
                'deadline_ts':int(datetime.fromisoformat(candidate['deadline']).timestamp()),
                'target_role_ids':[],'target_user_id':interaction.user.id,
                'record_points':False,'point_delta':1,'mention_targets':False,
                'present_emoji':'⭕','absent_emoji':'❌','title':DEMO_SIGN_TITLE,
                'body':f"活動：{discord.utils.escape_markdown(candidate.get('event_title','合成社課'))}\n"
                       f"日期：{candidate['class_date']}\n時間：{candidate['start'][11:16]}–{candidate['end'][11:16]}（台灣時間）\n"
                       f"地點：{discord.utils.escape_markdown(candidate['location'])}\n"
                       f"來源：{candidate.get('source','合成 Calendar API')}；僅本人為回覆對象。"}
            await bot.get_cog('Sign')._create_sign_from_payload(interaction,payload)

    @group.command(name='task',description='建立由你自己負責的合成任務')
    @app_commands.checks.cooldown(1,15,key=lambda i:(i.guild_id,i.user.id))
    async def task_command(interaction: discord.Interaction):
        if not await allowed(interaction):return
        async with lock(interaction.user.id,'task'):
            await interaction.response.defer(ephemeral=True)
            async with aiosqlite.connect(bot.settings.database_path) as db:
                cursor=await db.execute('''SELECT thread_id FROM club_tasks
                    WHERE guild_id=? AND creator_id=? AND assignee_id=? AND title=?
                      AND status NOT IN ('completed','cancelled') ORDER BY task_id DESC LIMIT 1''',
                    (bot.settings.guild_id,interaction.user.id,interaction.user.id,DEMO_TASK_TITLE))
                row=await cursor.fetchone()
            if row:
                return await interaction.followup.send('你已有試玩任務：'+
                    f'https://discord.com/channels/{bot.settings.guild_id}/{row[0]}',ephemeral=True)
            thread=await bot.get_cog('Task').create_task_from_values(
                guild_id=bot.settings.guild_id,creator_id=interaction.user.id,assignee_id=interaction.user.id,
                title=DEMO_TASK_TITLE,category='試玩',deadline_ts=int(time.time())+86400,
                description='合成練習：確認收到任務，提交「測試完成」，再由自己驗收。',
                deliverables='一則測試完成回覆',reminder_mode='none',unaccepted_reminder_seconds=0,
                reason='Reviewer requested their own synthetic task')
            await interaction.followup.send('已建立你的試玩任務：'+thread.jump_url,ephemeral=True)

    @group.command(name='finish',description='只取消你自己建立的試玩簽到')
    async def finish_command(interaction: discord.Interaction):
        if not await allowed(interaction):return
        async with lock(interaction.user.id,'sign'):
            event=await own_sign(interaction.user.id)
            if not event:
                return await interaction.response.send_message('你目前沒有進行中的試玩簽到。',ephemeral=True)
            await interaction.response.defer(ephemeral=True)
            async with aiosqlite.connect(bot.settings.database_path) as db:
                await db.execute('''UPDATE sign_events SET status='cancelled',closed_by=?,closed_ts=?,
                    close_summary='評審結束自己的試玩簽到' WHERE event_id=? AND guild_id=?
                    AND created_by=? AND title=? AND status='open' ''',
                    (interaction.user.id,int(time.time()),event['event_id'],bot.settings.guild_id,
                     interaction.user.id,DEMO_SIGN_TITLE))
                await db.commit()
            _,_,message=await bot.get_cog('Sign')._fetch_message_for_event(event)
            if message:
                await message.edit(content=message.content+'\n\n🛑 已結束試玩，不結算、不記點。',
                                   view=None,allowed_mentions=discord.AllowedMentions.none())
            await interaction.followup.send('已結束你自己的試玩簽到。',ephemeral=True)

    @group.error
    async def error(interaction,exc):
        text=('操作太快，請稍後再試。' if isinstance(exc,app_commands.CommandOnCooldown)
              else '試玩操作未完成，請管理員查看 bot 紀錄；不直接重送。')
        if interaction.response.is_done():await interaction.followup.send(text,ephemeral=True)
        else:await interaction.response.send_message(text,ephemeral=True)
        if not isinstance(exc,app_commands.CommandOnCooldown):
            import logging
            logging.error('Reviewer command failed',exc_info=(type(exc),exc,exc.__traceback__))
    bot.tree.add_command(group)
