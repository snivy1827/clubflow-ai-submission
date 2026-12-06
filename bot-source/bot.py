"""Standalone ClubFlow bot. Commands: doctor, invite, setup, run, offline-check."""
from __future__ import annotations
import argparse
import asyncio
from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import sys
from urllib.parse import urlencode

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import dotenv_values
from calendar_portal import CalendarPortal, PortalConfig
from review_policy import ReviewPolicy, review_description

ROOT = Path(__file__).resolve().parent.parent
FEATURES = ('cogs.sign', 'cogs.task', 'cogs.task_workflow', 'cogs.task_detect')

class ConfigurationError(Exception):
    pass

@dataclass
class Settings:
    token: str
    application_id: int
    guild_id: int
    private_dir: Path
    ai_enabled: bool = False
    groq_key: str = ''
    groq_model: str = 'openai/gpt-oss-20b'
    reviewer_demo: bool = False
    calendar_oauth: PortalConfig = field(default_factory=PortalConfig)
    task_review: ReviewPolicy = field(default_factory=ReviewPolicy)
    workflow_review: ReviewPolicy = field(default_factory=lambda: ReviewPolicy('creator'))

    @property
    def manifest_path(self):
        return self.private_dir / f'server-{self.application_id}-{self.guild_id}.json'

    @property
    def database_path(self):
        return self.private_dir / f'bot-{self.application_id}-{self.guild_id}.sqlite3'

def read_settings(path: Path, *, token_required=True) -> Settings:
    # Read only the explicitly named file, never an ambient production .env.
    if not path.is_file():
        raise ConfigurationError('找不到設定檔；請將 bot-source/.env.example 複製到 private/.env。')
    data = dotenv_values(path, interpolate=False)
    try:
        app_id, guild_id = int(data.get('DISCORD_APPLICATION_ID') or 0), int(data.get('GUILD_ID') or 0)
    except ValueError:
        raise ConfigurationError('DISCORD_APPLICATION_ID 與 GUILD_ID 必須是數字。') from None
    if min(app_id, guild_id) <= 0:
        raise ConfigurationError('請填入專用測試 Application ID 與伺服器 GUILD_ID。')
    token = data.get('DISCORD_TOKEN') or ''
    if token_required and not token:
        raise ConfigurationError('DISCORD_TOKEN 尚未設定。請在自己的私人設定檔填寫。')
    ai = str(data.get('TASK_DETECT_AI_ENABLED') or 'false').lower() in {'1','true','yes'}
    key = data.get('GROQ_API_KEY') or ''
    if ai and not key:
        raise ConfigurationError('啟用 AI 時需要 GROQ_API_KEY；可先設 false 測試任務及簽到。')
    try:
        oauth = PortalConfig(data.get('GOOGLE_OAUTH_CLIENT_ID') or '',
            data.get('GOOGLE_OAUTH_CLIENT_SECRET') or '', data.get('CLUBFLOW_OAUTH_BASE_URL') or '',
            int(data.get('CLUBFLOW_OAUTH_PORT') or 8765), data.get('CLUBFLOW_OAUTH_GATEWAY_SECRET') or '')
        oauth.validate()
        task_review = ReviewPolicy.from_values(data.get('TASK_REVIEW_POLICY'),
            data.get('TASK_REVIEW_ROLE_IDS'), default='creator_or_admin')
        workflow_review = ReviewPolicy.from_values(data.get('WORKFLOW_REVIEW_POLICY'),
            data.get('WORKFLOW_REVIEW_ROLE_IDS'), default='creator')
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from None
    return Settings(token, app_id, guild_id, path.resolve().parent, ai, key,
                    data.get('TASK_DETECT_GROQ_MODEL') or 'openai/gpt-oss-20b',
                    str(data.get('CLUBFLOW_REVIEWER_DEMO') or 'false').lower() in {'1','true','yes'},
                    oauth, task_review, workflow_review)

def invite_url(settings: Settings) -> str:
    permissions = discord.Permissions(view_channel=True, send_messages=True,
        read_message_history=True, embed_links=True, manage_channels=True,
        manage_roles=True, manage_threads=True, create_public_threads=True,
        send_messages_in_threads=True)
    return 'https://discord.com/oauth2/authorize?' + urlencode({
        'client_id': settings.application_id, 'scope': 'bot applications.commands',
        'permissions': permissions.value, 'guild_id': settings.guild_id, 'disable_guild_select':'true'})

def read_manifest(settings: Settings) -> dict:
    try:
        data = json.loads(settings.manifest_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise ConfigurationError('尚未初始化伺服器。請先執行 setup。') from None
    if data.get('application_id') != settings.application_id or data.get('guild_id') != settings.guild_id:
        raise ConfigurationError('伺服器設定與 Application／Guild ID 不一致。')
    required = ('chat_channel_id','attendance_channel_id','forum_channel_id',
                'admin_channel_id','audit_channel_id','participant_role_id')
    if any(not isinstance(data.get(k),int) or data[k] <= 0 for k in required):
        raise ConfigurationError('伺服器設定缺少有效的頻道或角色 ID。請重新檢查 setup。')
    return data

def configure_features(settings: Settings, manifest: dict) -> None:
    settings.private_dir.mkdir(parents=True,exist_ok=True)
    values = {
        'DB_PATH': str(settings.database_path),
        'TASK_FORUM_CHANNEL_ID': str(manifest['forum_channel_id']),
        'TASK_DETECT_CHANNEL_IDS': str(manifest['chat_channel_id']),
        'TASK_DETECT_EXCLUDED_CHANNEL_IDS': '', 'TASK_DETECT_ADMIN_USER_IDS': '',
        'TASK_DETECT_ADMIN_CHANNEL_ID': str(manifest['admin_channel_id']),
        'DM_REPORT_CHANNEL_ID': str(manifest['audit_channel_id']),
        'TASK_DETECT_AI_ENABLED': str(settings.ai_enabled).lower(),
        'GROQ_API_KEY': settings.groq_key, 'TASK_DETECT_GROQ_MODEL': settings.groq_model,
    }
    os.environ.update(values)

async def check_identity(client, settings):
    app = await client.application_info()
    if app.id != settings.application_id:
        raise ConfigurationError('Token 所屬 Application ID 不符；停止，沒有同步指令或建立資源。')

async def ensure_trial_forum_tags(forum):
    # Task.create_task_from_values requires an existing category tag, distinct
    # from status tags. Keep every existing tag and make setup repeatable.
    matches=[tag for tag in forum.available_tags if tag.name=='試玩']
    if len(matches)>1:
        raise ConfigurationError('測試論壇有多個「試玩」標籤，請先確認。')
    if not matches:
        if len(forum.available_tags)>=20:
            raise ConfigurationError('測試論壇標籤已滿，無法新增「試玩」分類。')
        await forum.create_tag(name='試玩',reason='ClubFlow test setup: task category')

async def provision_server(client, settings: Settings) -> dict:
    await check_identity(client, settings)
    guild = await client.fetch_guild(settings.guild_id)
    channels = await guild.fetch_channels()
    categories = [c for c in channels if isinstance(c,discord.CategoryChannel) and c.name=='ClubFlow Test']
    if len(categories)>1:
        raise ConfigurationError('找到多個 ClubFlow Test 分類，請先確認目標。')
    category = categories[0] if categories else await guild.create_category('ClubFlow Test',reason='ClubFlow test setup')
    roles = await guild.fetch_roles()
    matches = [r for r in roles if r.name=='ClubFlow 測試學員']
    if len(matches)>1:
        raise ConfigurationError('找到多個測試學員角色，請先確認目標。')
    role = matches[0] if matches else await guild.create_role(name='ClubFlow 測試學員',reason='ClubFlow test setup')
    if role.permissions.value != 0 or role.managed:
        raise ConfigurationError('測試學員角色含額外權限或由其他應用管理；停止，不自動使用。')
    bot_member = await guild.fetch_member(client.user.id)
    private_overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False),
                          bot_member: discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)}
    async def channel(name, forum=False, private=False):
        existing=[c for c in channels if c.category_id==category.id and c.name==name]
        expected=discord.ForumChannel if forum else discord.TextChannel
        if len(existing)>1 or (existing and not isinstance(existing[0],expected)):
            raise ConfigurationError('測試分類有同名但不相容的頻道，請先確認。')
        if existing:return existing[0]
        kwargs={'category':category,'reason':'ClubFlow test setup'}
        if private:kwargs['overwrites']=private_overwrites
        return await (guild.create_forum(name,**kwargs) if forum else guild.create_text_channel(name,**kwargs))
    chat=await channel('clubflow-chat')
    attendance=await channel('clubflow-sign')
    forum=await channel('clubflow-tasks',forum=True)
    await ensure_trial_forum_tags(forum)
    admin=await channel('clubflow-admin',private=True)
    audit=await channel('clubflow-audit',private=True)
    data={'application_id':settings.application_id,'guild_id':guild.id,'category_id':category.id,
          'chat_channel_id':chat.id,'attendance_channel_id':attendance.id,'forum_channel_id':forum.id,
          'admin_channel_id':admin.id,'audit_channel_id':audit.id,'participant_role_id':role.id}
    settings.private_dir.mkdir(parents=True,exist_ok=True)
    temp=settings.manifest_path.with_suffix('.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    temp.replace(settings.manifest_path)
    return data

class GuildCommandTree(app_commands.CommandTree):
    async def interaction_check(self, interaction):
        if interaction.guild_id != self.client.settings.guild_id:
            await interaction.response.send_message('此 bot 僅在設定的測試伺服器使用。',ephemeral=True)
            return False
        return True

class ClubFlowBot(commands.Bot):
    def __init__(self,settings: Settings,manifest: dict):
        self.settings,self.manifest=settings,manifest
        self.calendar_portal = CalendarPortal(settings.calendar_oauth)
        intents=discord.Intents.default();intents.members=True;intents.message_content=True
        super().__init__(command_prefix=commands.when_mentioned,intents=intents,
                         tree_cls=GuildCommandTree,application_id=settings.application_id)
        @self.tree.command(name='clubflow_join',description='加入測試學員角色，體驗指定對象的簽到')
        async def join(interaction: discord.Interaction):
            role=interaction.guild.get_role(self.manifest['participant_role_id'])
            if role is None or role.permissions.value != 0 or role.managed:
                return await interaction.response.send_message('測試角色不存在或權限已變更，請管理員檢查 setup。',ephemeral=True)
            await interaction.user.add_roles(role,reason='User requested ClubFlow test role')
            await interaction.response.send_message('已加入測試學員，可回覆指定此角色的簽到。',ephemeral=True)
        @self.tree.command(name='clubflow_status',description='查看測試 bot 的功能與設定狀態')
        async def status(interaction: discord.Interaction):
            await interaction.response.send_message(
                'ClubFlow 已啟動。\n任務：/task create、/task workflow\n簽到：/sign create\n'
                '候選：/taskdetect inbox\nAI 模型分析：'+('已設定' if settings.ai_enabled else '關閉，使用規則整理')+
                '\n一般任務驗收：'+review_description(settings.task_review)+
                '\n流程任務驗收：'+review_description(settings.workflow_review)+
                ('\n評審試玩：在 #clubflow-chat 使用 /try help' if settings.reviewer_demo else ''),ephemeral=True)
        if settings.reviewer_demo:
            from reviewer import register
            register(self)

    async def load_features(self):
        from db import init_db
        await init_db()
        for feature in FEATURES:
            logging.info('Loading %s',feature)
            await self.load_extension(feature)

    async def setup_hook(self):
        await check_identity(self,self.settings)
        # Fetch only the selected guild; do not sync global commands.
        await self.fetch_guild(self.settings.guild_id)
        await self.load_features()
        guild=discord.Object(id=self.settings.guild_id)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        if self.settings.reviewer_demo:
            await self.calendar_portal.start()

    async def close(self):
        await self.calendar_portal.close()
        await super().close()

    async def on_ready(self):
        logging.info('ClubFlow ready; four feature modules loaded; guild commands synchronized.')

    async def on_message(self,message):
        if message.guild is not None and message.guild.id!=self.settings.guild_id:return
        await self.process_commands(message)

async def online(action,settings):
    if action=='setup':
        async with discord.Client(intents=discord.Intents.none()) as client:
            await client.login(settings.token)
            data=await provision_server(client,settings)
            print(json.dumps({'ok':True,'server_initialized':True,'resources':data},ensure_ascii=True))
    else:
        manifest=read_manifest(settings)
        configure_features(settings,manifest)
        async with ClubFlowBot(settings,manifest) as bot:
            await bot.start(settings.token)

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['doctor','invite','setup','run','offline-check'])
    parser.add_argument('--env-file',type=Path,default=ROOT/'private/.env')
    args=parser.parse_args(argv)
    try:
        if args.action=='offline-check':
            from offline_check import run
            return asyncio.run(run())
        settings=read_settings(args.env_file,token_required=args.action!='invite')
        if args.action=='invite':print(invite_url(settings));return 0
        if args.action=='doctor':
            print(json.dumps({'ok':True,'python':sys.version.split()[0],
                'discord_py':discord.__version__,'token_present':bool(settings.token),
                'server_initialized':settings.manifest_path.exists(),'ai_enabled':settings.ai_enabled,
                'private_database':str(settings.database_path)},ensure_ascii=True));return 0
        asyncio.run(online(args.action,settings));return 0
    except ConfigurationError as exc:
        print(str(exc),file=sys.stderr);return 2
    except discord.LoginFailure:
        print('Discord 登入失敗，請檢查專用 bot token。',file=sys.stderr);return 3
    except discord.PrivilegedIntentsRequired:
        print('請在專用 Application 啟用 Server Members Intent 與 Message Content Intent。',file=sys.stderr);return 4
    except discord.Forbidden:
        print('Discord 權限不足；請檢查邀請的 bot 權限及目標伺服器。',file=sys.stderr);return 5
    except discord.HTTPException as exc:
        print(f'Discord API 失敗：HTTP {exc.status}，代碼 {exc.code}。',file=sys.stderr);return 6
    except commands.ExtensionFailed as exc:
        print(f'功能模組 {exc.name} 載入失敗：{type(exc.original).__name__}。',file=sys.stderr);return 7
    except KeyboardInterrupt:return 0

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO,format='%(levelname)s %(name)s: %(message)s')
    raise SystemExit(main())
