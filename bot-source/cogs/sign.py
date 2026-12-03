# Submission source-review copy; upstream production files were not edited.
import logging
import os
import time
from datetime import datetime, timedelta, timezone

import aiosqlite
import discord
from cogs.dm_audit import send_audited_dm
from discord import app_commands
from discord.ext import commands, tasks

DB_PATH = os.getenv("DB_PATH", "data/bot.db")
TW_TZ = timezone(timedelta(hours=8))

PRESENT_EMOJI_DEFAULT = "⭕"
ABSENT_EMOJI_DEFAULT = "❌"

SIGN_STATUS_OPEN = "open"
SIGN_STATUS_CLOSED = "closed"
SIGN_STATUS_CANCELLED = "cancelled"
SIGN_REMINDER_LEAD_SECONDS = 6 * 60 * 60
SIGN_REMINDER_DELIVERY = "dm_sign_reminder"
SIGN_REMINDER_CLAIM_LEASE_SECONDS = 15 * 60
LOGGER = logging.getLogger(__name__)

PARTICIPANT_PRESENT = "present"
PARTICIPANT_ABSENT = "absent"
PARTICIPANT_MISSING = "missing"
PARTICIPANT_NO_RESPONSE = "no_response"


def _now_ts() -> int:
    return int(time.time())


def _fmt_dt(ts: int | None) -> str:
    if not ts:
        return "未設定"
    return datetime.fromtimestamp(int(ts), TW_TZ).strftime("%Y-%m-%d %H:%M")


def _parse_tw_datetime(text: str | None) -> int | None:
    if not text:
        return None
    value = text.strip()
    formats = ["%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%m-%d %H:%M", "%m/%d %H:%M"]
    for fmt in formats:
        try:
            dt = datetime.strptime(value, fmt)
            if "%Y" not in fmt:
                dt = dt.replace(year=datetime.now(TW_TZ).year)
            dt = dt.replace(tzinfo=TW_TZ)
            return int(dt.timestamp())
        except ValueError:
            continue
    raise ValueError("時間格式錯誤，請使用 2026-05-11 20:00 或 05-11 20:00。")


def _clip(text: str, limit: int = 900) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _reminder_is_due(deadline_ts: int, now_ts: int) -> bool:
    return int(deadline_ts) - SIGN_REMINDER_LEAD_SECONDS <= int(now_ts) < int(deadline_ts)


def _missing_reminder_ids(expected_ids: set[int], responded_ids: set[int], already_reminded_ids: set[int]) -> set[int]:
    return set(expected_ids) - set(responded_ids) - set(already_reminded_ids)


def _unique_target_role_ids(*roles) -> list[int]:
    role_ids = []
    seen = set()
    for role in roles:
        if role is None:
            continue
        role_id = int(role.id)
        if role_id not in seen:
            seen.add(role_id)
            role_ids.append(role_id)
    return role_ids


def _format_response_roster(*, present_names: list[str], absent_names: list[str]) -> str:
    def line(label: str, names: list[str]) -> str:
        joined = "、".join(names) if names else "尚無人回覆"
        return f"{label}（{len(names)} 人）：{joined}"

    return "\n".join(
        [
            "目前回覆名單：",
            line("會到／準時回覆", present_names),
            line("請假／不會到", absent_names),
        ]
    )


def _reminder_notice(*, title: str, deadline_text: str, message_link: str) -> str:
    return (
        f"⏰ **簽到提醒**：你尚未回覆「{title}」。\n"
        f"截止時間：`{deadline_text}`（臺灣時間）\n"
        "請開啟下方公告，使用按鈕回覆會到／準時回覆，或請假／不會到。\n"
        f"公告連結：{message_link}"
    )


class SignBodyModal(discord.ui.Modal):
    def __init__(self, cog: "Sign", payload: dict):
        super().__init__(title="建立簽到／回覆公告")
        self.cog = cog
        self.payload = payload

        self.title_input = discord.ui.TextInput(
            label="公告標題",
            style=discord.TextStyle.short,
            required=True,
            max_length=100,
            placeholder="例如：下週社課簽到中",
        )
        self.body = discord.ui.TextInput(
            label="公告內文",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=1800,
            placeholder="可換行輸入，例如：\n日期：5/12（二）\n時間：1900-2100\n地點：正心0516",
        )
        self.add_item(self.title_input)
        self.add_item(self.body)

    async def on_submit(self, interaction: discord.Interaction):
        self.payload["title"] = str(self.title_input.value).strip()
        self.payload["body"] = str(self.body.value).strip()
        await self.cog._create_sign_from_payload(interaction, self.payload)


class SignResponseButton(discord.ui.Button):
    def __init__(self, cog: "Sign", event_id: int, status: str, label: str, style: discord.ButtonStyle):
        super().__init__(label=label, style=style, custom_id=f"sign_response:{int(event_id)}:{status}")
        self.cog = cog
        self.event_id = int(event_id)
        self.status = status

    async def callback(self, interaction: discord.Interaction):
        await self.cog._handle_sign_button(interaction, event_id=self.event_id, status=self.status)


class SignResponseView(discord.ui.View):
    def __init__(self, cog: "Sign", event_id: int):
        super().__init__(timeout=None)
        self.add_item(SignResponseButton(cog, event_id, "present", "會到／準時回覆", discord.ButtonStyle.success))
        self.add_item(SignResponseButton(cog, event_id, "absent", "請假／不會到", discord.ButtonStyle.secondary))


class Sign(commands.Cog):
    """Timed sign/response announcements with button tracking."""

    sign_group = app_commands.Group(name="sign", description="簽到與回覆紀錄")

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.close_due_signs.start()

    def cog_unload(self):
        self.close_due_signs.cancel()

    async def cog_load(self):
        await self._init_tables()
        await self._register_open_views()

    def _is_admin(self, interaction: discord.Interaction) -> bool:
        return bool(interaction.user.guild_permissions.manage_guild)

    async def _init_tables(self):
        db_dir = os.path.dirname(DB_PATH)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS sign_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL DEFAULT 0,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL DEFAULT '',
                    deadline_ts INTEGER NOT NULL DEFAULT 0,
                    present_emoji TEXT NOT NULL DEFAULT '⭕',
                    absent_emoji TEXT NOT NULL DEFAULT '❌',
                    record_points INTEGER NOT NULL DEFAULT 0,
                    point_delta INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_by INTEGER NOT NULL DEFAULT 0,
                    created_ts INTEGER NOT NULL DEFAULT 0,
                    closed_by INTEGER NOT NULL DEFAULT 0,
                    closed_ts INTEGER NOT NULL DEFAULT 0,
                    close_summary TEXT NOT NULL DEFAULT ''
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS sign_event_targets (
                    event_id INTEGER NOT NULL,
                    target_type TEXT NOT NULL,
                    target_id INTEGER NOT NULL,
                    PRIMARY KEY (event_id, target_type, target_id)
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS sign_participants (
                    event_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'no_response',
                    emoji TEXT NOT NULL DEFAULT '',
                    reacted_ts INTEGER NOT NULL DEFAULT 0,
                    updated_ts INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (event_id, user_id)
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS point_logs (
                    point_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL DEFAULT 0,
                    user_id INTEGER NOT NULL,
                    event_id INTEGER NOT NULL DEFAULT 0,
                    delta INTEGER NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    created_by INTEGER NOT NULL DEFAULT 0,
                    created_ts INTEGER NOT NULL DEFAULT 0,
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    deleted_by INTEGER NOT NULL DEFAULT 0,
                    deleted_ts INTEGER NOT NULL DEFAULT 0,
                    delete_reason TEXT NOT NULL DEFAULT ''
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS notification_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_type TEXT NOT NULL DEFAULT '',
                    source_id INTEGER NOT NULL DEFAULT 0,
                    guild_id INTEGER NOT NULL DEFAULT 0,
                    target_type TEXT NOT NULL DEFAULT '',
                    target_id INTEGER NOT NULL DEFAULT 0,
                    delivery_type TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL DEFAULT '',
                    success INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT NOT NULL DEFAULT '',
                    created_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS sign_reminder_claims (
                    event_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'claimed',
                    claimed_ts INTEGER NOT NULL DEFAULT 0,
                    sent_ts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (event_id, user_id)
                )
                """
            )
            await db.commit()

    def _row_to_event(self, row):
        if not row:
            return None
        return {
            "event_id": row[0],
            "guild_id": row[1],
            "channel_id": row[2],
            "message_id": row[3],
            "title": row[4],
            "body": row[5] or "",
            "deadline_ts": row[6],
            "present_emoji": row[7] or PRESENT_EMOJI_DEFAULT,
            "absent_emoji": row[8] or ABSENT_EMOJI_DEFAULT,
            "record_points": bool(row[9]),
            "point_delta": row[10],
            "status": row[11],
            "created_by": row[12],
            "created_ts": row[13],
            "closed_by": row[14],
            "closed_ts": row[15],
            "close_summary": row[16] or "",
        }

    async def _event_by_message(self, message_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                """
                SELECT event_id, guild_id, channel_id, message_id, title, body,
                       deadline_ts, present_emoji, absent_emoji, record_points,
                       point_delta, status, created_by, created_ts, closed_by,
                       closed_ts, close_summary
                FROM sign_events
                WHERE message_id = ? AND status = ?
                """,
                (int(message_id), SIGN_STATUS_OPEN),
            )
            row = await cur.fetchone()
        return self._row_to_event(row)

    async def _event_by_id(self, event_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                """
                SELECT event_id, guild_id, channel_id, message_id, title, body,
                       deadline_ts, present_emoji, absent_emoji, record_points,
                       point_delta, status, created_by, created_ts, closed_by,
                       closed_ts, close_summary
                FROM sign_events
                WHERE event_id = ?
                """,
                (int(event_id),),
            )
            row = await cur.fetchone()
        return self._row_to_event(row)

    async def _register_open_views(self):
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                "SELECT event_id, message_id FROM sign_events WHERE status = ? AND message_id > 0",
                (SIGN_STATUS_OPEN,),
            )
            rows = await cur.fetchall()
        for event_id, message_id in rows:
            view = SignResponseView(self, int(event_id))
            self.bot.add_view(view, message_id=int(message_id))
            try:
                event = await self._event_by_id(int(event_id))
                if not event:
                    continue
                guild, channel, message = await self._fetch_message_for_event(event)
                if message:
                    counts = await self._response_counts(event)
                    await message.edit(
                        content=await self._render_event_content(event, counts),
                        view=view,
                    )
            except Exception:
                LOGGER.exception("failed to restore sign buttons event=%s message=%s", event_id, message_id)

    async def _handle_sign_button(self, interaction: discord.Interaction, *, event_id: int, status: str):
        event = await self._event_by_id(event_id)
        if not event or event["status"] != SIGN_STATUS_OPEN:
            return await interaction.response.send_message("這則簽到公告已經關閉或取消。", ephemeral=True)
        if status not in {PARTICIPANT_PRESENT, PARTICIPANT_ABSENT}:
            return await interaction.response.send_message("無效的簽到按鈕。", ephemeral=True)
        if _now_ts() > int(event["deadline_ts"]):
            return await interaction.response.send_message(
                f"這則公告的回覆時間已於 `{_fmt_dt(event['deadline_ts'])}` 結束。",
                ephemeral=True,
            )

        expected_ids = {int(member.id) for member in await self._expected_members(event)}
        user_id = int(interaction.user.id)
        if user_id not in expected_ids:
            return await interaction.response.send_message(
                "你不在這則公告的指定回覆身分組或名單內，因此不能使用這個簽到按鈕。",
                ephemeral=True,
            )

        await self._set_participant(event["event_id"], user_id, status, "", _now_ts())
        counts = await self._response_counts(event)
        _, _, message = await self._fetch_message_for_event(event)
        if message:
            await message.edit(
                content=await self._render_event_content(event, counts),
                view=SignResponseView(self, int(event["event_id"])),
            )
        label = "會到／準時回覆" if status == PARTICIPANT_PRESENT else "請假／不會到"
        await interaction.response.send_message(
            f"✅ 已記錄你的回覆：{label}。\n"
            f"目前統計：會到／準時回覆：{counts['present']} 人｜"
            f"請假／不會到：{counts['absent']} 人｜尚未回覆：{counts['missing']} 人。",
            ephemeral=True,
        )

    async def _render_event_content(self, event: dict, counts: dict[str, int]) -> str:
        guild = self.bot.get_guild(int(event["guild_id"]))
        mentions = []
        if guild:
            for target_type, target_id in await self._targets_for_event(event["event_id"]):
                if target_type == "role":
                    role = guild.get_role(int(target_id))
                    if role:
                        mentions.append(role.mention)
                elif target_type == "user":
                    member = guild.get_member(int(target_id))
                    if member:
                        mentions.append(member.mention)
        content = self._event_message_content(
            title=event["title"], body=event["body"], mentions=mentions,
            deadline_ts=event["deadline_ts"],
        )
        return (
            f"{content}\n\n"
            f"目前統計：會到／準時回覆：{counts['present']} 人｜"
            f"請假／不會到：{counts['absent']} 人｜尚未回覆：{counts['missing']} 人\n\n"
            f"{_format_response_roster(**await self._response_roster(event))}"
        )

    async def _response_counts(self, event: dict) -> dict[str, int]:
        expected_ids = {int(member.id) for member in await self._expected_members(event)}
        if not expected_ids:
            return {"present": 0, "absent": 0, "missing": 0}
        placeholders = ",".join("?" for _ in expected_ids)
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                f"SELECT user_id, status FROM sign_participants WHERE event_id = ? AND user_id IN ({placeholders})",
                (int(event["event_id"]), *sorted(expected_ids)),
            )
            rows = await cur.fetchall()
        present = sum(1 for user_id, status in rows if int(user_id) in expected_ids and status == PARTICIPANT_PRESENT)
        absent = sum(1 for user_id, status in rows if int(user_id) in expected_ids and status == PARTICIPANT_ABSENT)
        return {"present": present, "absent": absent, "missing": len(expected_ids) - present - absent}

    async def _response_roster(self, event: dict) -> dict[str, list[str]]:
        expected_members = await self._expected_members(event)
        member_by_id = {int(member.id): member for member in expected_members}
        if not member_by_id:
            return {"present_names": [], "absent_names": []}

        placeholders = ",".join("?" for _ in member_by_id)
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                f"SELECT user_id, status FROM sign_participants WHERE event_id = ? AND user_id IN ({placeholders})",
                (int(event["event_id"]), *sorted(member_by_id)),
            )
            rows = await cur.fetchall()

        names = {PARTICIPANT_PRESENT: [], PARTICIPANT_ABSENT: []}
        for user_id, status in rows:
            member = member_by_id.get(int(user_id))
            if member is None or status not in names:
                continue
            display_name = getattr(member, "display_name", None) or getattr(member, "name", None) or str(user_id)
            names[status].append(str(display_name))
        for status in names:
            names[status].sort(key=lambda name: name.casefold())
        return {
            "present_names": names[PARTICIPANT_PRESENT],
            "absent_names": names[PARTICIPANT_ABSENT],
        }

    async def _targets_for_event(self, event_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                "SELECT target_type, target_id FROM sign_event_targets WHERE event_id = ?",
                (int(event_id),),
            )
            return await cur.fetchall()

    async def _log_notification(self, *, source_id: int, guild_id: int, target_type: str, target_id: int, delivery_type: str, content: str, success: bool, error_message: str = ""):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO notification_logs(source_type, source_id, guild_id, target_type, target_id, delivery_type, content, success, error_message, created_ts)
                VALUES ('sign_event', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (int(source_id or 0), int(guild_id or 0), target_type, int(target_id or 0), delivery_type, _clip(content, 1500), 1 if success else 0, _clip(error_message, 500), _now_ts()),
            )
            await db.commit()

    async def _responded_ids(self, event_id: int) -> set[int]:
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                """
                SELECT user_id FROM sign_participants
                WHERE event_id = ? AND status IN (?, ?) AND reacted_ts > 0
                """,
                (int(event_id), PARTICIPANT_PRESENT, PARTICIPANT_ABSENT),
            )
            rows = await cur.fetchall()
        return {int(row[0]) for row in rows}

    async def _reminder_claimed_ids(self, event_id: int) -> set[int]:
        now = _now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                """
                SELECT user_id FROM sign_reminder_claims
                WHERE event_id = ? AND (
                    status = 'sent' OR
                    (status = 'claimed' AND claimed_ts > ?)
                )
                """,
                (int(event_id), now - SIGN_REMINDER_CLAIM_LEASE_SECONDS),
            )
            rows = await cur.fetchall()
        claimed_ids = {int(row[0]) for row in rows}
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                """
                SELECT target_id FROM notification_logs
                WHERE source_type = 'sign_event' AND source_id = ?
                  AND delivery_type = ? AND target_type = 'user' AND success = 1
                """,
                (int(event_id), SIGN_REMINDER_DELIVERY),
            )
            rows = await cur.fetchall()
        return claimed_ids | {int(row[0]) for row in rows}

    async def _claim_reminder(self, event_id: int, user_id: int) -> bool:
        now = _now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                """
                INSERT INTO sign_reminder_claims(event_id, user_id, status, claimed_ts)
                VALUES (?, ?, 'claimed', ?)
                ON CONFLICT(event_id, user_id) DO UPDATE SET
                    status = 'claimed',
                    claimed_ts = excluded.claimed_ts
                WHERE sign_reminder_claims.status = 'claimed'
                  AND sign_reminder_claims.claimed_ts <= ?
                """,
                (int(event_id), int(user_id), now, now - SIGN_REMINDER_CLAIM_LEASE_SECONDS),
            )
            await db.commit()
        return cur.rowcount == 1

    async def _release_reminder_claim(self, event_id: int, user_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "DELETE FROM sign_reminder_claims WHERE event_id = ? AND user_id = ? AND status = 'claimed'",
                (int(event_id), int(user_id)),
            )
            await db.commit()

    async def _mark_reminder_sent(self, event_id: int, user_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                UPDATE sign_reminder_claims
                SET status = 'sent', sent_ts = ?
                WHERE event_id = ? AND user_id = ?
                """,
                (_now_ts(), int(event_id), int(user_id)),
            )
            await db.commit()

    async def _send_sign_reminders(self, event: dict, now_ts: int | None = None):
        now = int(now_ts if now_ts is not None else _now_ts())
        deadline_ts = int(event["deadline_ts"])
        if event["status"] != SIGN_STATUS_OPEN or not _reminder_is_due(deadline_ts, now):
            return

        expected_members = await self._expected_members(event)
        expected_ids = {int(member.id) for member in expected_members}
        responded_ids = await self._responded_ids(event["event_id"])
        already_reminded_ids = await self._reminder_claimed_ids(event["event_id"])
        missing_ids = _missing_reminder_ids(expected_ids, responded_ids, already_reminded_ids)
        if not missing_ids:
            return

        message_link = f"https://discord.com/channels/{event['guild_id']}/{event['channel_id']}/{event['message_id']}"
        dm_text = _reminder_notice(
            title=event["title"],
            deadline_text=_fmt_dt(deadline_ts),
            message_link=message_link,
        )
        member_by_id = {int(member.id): member for member in expected_members}
        for user_id in missing_ids:
            member = member_by_id.get(user_id)
            if not member:
                continue
            if not await self._claim_reminder(event["event_id"], user_id):
                continue
            try:
                await send_audited_dm(self.bot, member, dm_text)
            except Exception as error:
                await self._release_reminder_claim(event["event_id"], user_id)
                LOGGER.warning("failed to send sign reminder event=%s user=%s: %s", event["event_id"], user_id, error)
                await self._log_notification(
                    source_id=event["event_id"], guild_id=event["guild_id"],
                    target_type="user", target_id=user_id,
                    delivery_type=SIGN_REMINDER_DELIVERY, content=dm_text,
                    success=False, error_message=str(error),
                )
            else:
                try:
                    await self._log_notification(
                        source_id=event["event_id"], guild_id=event["guild_id"],
                        target_type="user", target_id=user_id,
                        delivery_type=SIGN_REMINDER_DELIVERY, content=dm_text, success=True,
                    )
                except Exception:
                    LOGGER.exception("failed to log sign reminder result event=%s user=%s", event["event_id"], user_id)
                try:
                    await self._mark_reminder_sent(event["event_id"], user_id)
                except Exception:
                    LOGGER.exception("failed to mark sign reminder sent event=%s user=%s", event["event_id"], user_id)

    async def _point_total(self, user_id: int, guild_id: int | None = None) -> int:
        async with aiosqlite.connect(DB_PATH) as db:
            if guild_id:
                cur = await db.execute(
                    "SELECT COALESCE(SUM(delta), 0) FROM point_logs WHERE user_id = ? AND guild_id = ? AND is_deleted = 0",
                    (int(user_id), int(guild_id)),
                )
            else:
                cur = await db.execute(
                    "SELECT COALESCE(SUM(delta), 0) FROM point_logs WHERE user_id = ? AND is_deleted = 0",
                    (int(user_id),),
                )
            row = await cur.fetchone()
        return int(row[0] or 0)

    async def _expected_members(self, event: dict) -> list[discord.Member]:
        guild = self.bot.get_guild(int(event["guild_id"]))
        if not guild:
            return []
        targets = await self._targets_for_event(event["event_id"])
        member_map: dict[int, discord.Member] = {}
        for target_type, target_id in targets:
            if target_type == "role":
                role = guild.get_role(int(target_id))
                if role:
                    for member in role.members:
                        if not member.bot:
                            member_map[int(member.id)] = member
            elif target_type == "user":
                member = guild.get_member(int(target_id))
                if member and not member.bot:
                    member_map[int(member.id)] = member
        return list(member_map.values())

    def _event_message_content(self, *, title: str, body: str, mentions: list[str], deadline_ts: int) -> str:
        prefix = " ".join(mentions).strip()
        lines = []
        if prefix:
            lines.append(prefix)
        lines.append(f"**{title.strip()}**")
        if body.strip():
            lines.append(body.strip())
        lines.append("")
        lines.append("請使用下方按鈕回覆：會到／準時回覆，或請假／不會到")
        lines.append(f"請在 `{_fmt_dt(deadline_ts)}` 前完成回覆")
        return "\n".join(lines)

    @sign_group.command(name="create", description="建立簽到／回覆紀錄公告")
    @app_commands.describe(
        channel="公告要發送到哪個頻道",
        deadline="截止時間，如 2026-05-11 20:00 或 05-11 20:00",
        target_role="需要回覆的身分組，可不填",
        target_role_2="需要回覆的第二個身分組，可不填",
        target_role_3="需要回覆的第三個身分組，可不填",
        target_user="需要回覆的個人，可不填",
        record_points="未回覆者是否要記點",
        point_delta="record_points=True 時，每位未回覆者增加幾點",
        mention_targets="公告時是否標註指定身分組／個人",
    )
    async def create_sign(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        deadline: str,
        target_role: discord.Role | None = None,
        target_role_2: discord.Role | None = None,
        target_role_3: discord.Role | None = None,
        target_user: discord.Member | None = None,
        record_points: bool = False,
        point_delta: int = 1,
        mention_targets: bool = True,
    ):
        if not self._is_admin(interaction):
            return await interaction.response.send_message("需要伺服器管理權限。", ephemeral=True)
        target_role_ids = _unique_target_role_ids(target_role, target_role_2, target_role_3)
        if not target_role_ids and target_user is None:
            return await interaction.response.send_message("請至少指定 target_role 或 target_user 其中一個。", ephemeral=True)
        try:
            deadline_ts = _parse_tw_datetime(deadline)
        except ValueError as e:
            return await interaction.response.send_message(str(e), ephemeral=True)
        if not deadline_ts or deadline_ts <= _now_ts():
            return await interaction.response.send_message("deadline 必須晚於現在。", ephemeral=True)
        if record_points and int(point_delta) == 0:
            return await interaction.response.send_message("record_points=True 時，point_delta 不能為 0。", ephemeral=True)

        payload = {
            "channel_id": int(channel.id),
            "deadline_ts": int(deadline_ts),
            "target_role_ids": target_role_ids,
            "target_user_id": int(target_user.id) if target_user else 0,
            "present_emoji": PRESENT_EMOJI_DEFAULT,
            "absent_emoji": ABSENT_EMOJI_DEFAULT,
            "record_points": bool(record_points),
            "point_delta": int(point_delta),
            "mention_targets": bool(mention_targets),
        }
        await interaction.response.send_modal(SignBodyModal(self, payload))

    @sign_group.command(name="cancel", description="取消簽到／回覆公告（不結算、不記點、不私訊）")
    @app_commands.describe(event_id="要取消的簽到公告編號", reason="取消原因")
    async def cancel_sign(self, interaction: discord.Interaction, event_id: int, reason: str = "手動取消"):
        if not self._is_admin(interaction):
            return await interaction.response.send_message("需要伺服器管理權限。", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        event = await self._event_by_id(event_id)
        if not event:
            return await interaction.followup.send("找不到這筆簽到公告。", ephemeral=True)
        if event["status"] != SIGN_STATUS_OPEN:
            return await interaction.followup.send(f"這筆簽到公告目前狀態為 `{event['status']}`，不需要取消。", ephemeral=True)

        reason = (reason or "手動取消").strip()
        summary = f"簽到公告 `#{event_id}` 已取消｜原因：{reason}"

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                UPDATE sign_events
                SET status = ?, closed_by = ?, closed_ts = ?, close_summary = ?
                WHERE event_id = ?
                """,
                (SIGN_STATUS_CANCELLED, int(interaction.user.id), _now_ts(), summary, int(event_id)),
            )
            await db.commit()

        guild, channel, _ = await self._fetch_message_for_event(event)
        if channel:
            try:
                await channel.send(
                    f"🛑 {summary}\n此公告不會再自動結算，也不會記點或私訊未回覆者。",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                logging.exception("failed to send sign cancel notice")

        await interaction.followup.send(
            f"✅ 已取消簽到公告 `#{event_id}`。\n不會結算、不會記點、不會私訊未回覆者。\n原因：{reason}",
            ephemeral=True,
        )

    async def _create_sign_from_payload(self, interaction: discord.Interaction, payload: dict):
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        channel = interaction.guild.get_channel(payload["channel_id"]) if interaction.guild else None
        if not isinstance(channel, discord.TextChannel):
            return await interaction.followup.send("找不到公告頻道。", ephemeral=True)

        mentions = []
        allowed_mentions = discord.AllowedMentions.none()
        if payload["mention_targets"]:
            allowed_mentions = discord.AllowedMentions(roles=True, users=True, everyone=False)
            for role_id in payload["target_role_ids"]:
                role = interaction.guild.get_role(role_id)
                if role:
                    mentions.append(role.mention)
            if payload["target_user_id"]:
                member = interaction.guild.get_member(payload["target_user_id"])
                if member:
                    mentions.append(member.mention)

        content = self._event_message_content(
            title=payload["title"], body=payload["body"], mentions=mentions,
            deadline_ts=payload["deadline_ts"],
        )
        try:
            msg = await channel.send(content, allowed_mentions=allowed_mentions)
        except Exception as e:
            logging.exception("failed to send sign event")
            return await interaction.followup.send(f"公告發送失敗：{e}", ephemeral=True)

        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                """
                INSERT INTO sign_events(
                    guild_id, channel_id, message_id, title, body, deadline_ts,
                    present_emoji, absent_emoji, record_points, point_delta,
                    status, created_by, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(interaction.guild_id or 0), int(channel.id), int(msg.id),
                    payload["title"], payload["body"], payload["deadline_ts"],
                    payload["present_emoji"], payload["absent_emoji"],
                    1 if payload["record_points"] else 0, payload["point_delta"],
                    SIGN_STATUS_OPEN, int(interaction.user.id), _now_ts(),
                ),
            )
            event_id = int(cur.lastrowid)
            for role_id in payload["target_role_ids"]:
                await db.execute("INSERT OR IGNORE INTO sign_event_targets(event_id, target_type, target_id) VALUES (?, 'role', ?)", (event_id, role_id))
            if payload["target_user_id"]:
                await db.execute("INSERT OR IGNORE INTO sign_event_targets(event_id, target_type, target_id) VALUES (?, 'user', ?)", (event_id, payload["target_user_id"]))
            await db.commit()

        event = await self._event_by_id(event_id)
        counts = await self._response_counts(event) if event else {"present": 0, "absent": 0, "missing": 0}
        rendered_content = await self._render_event_content(event, counts) if event else content
        await self._log_notification(source_id=event_id, guild_id=int(interaction.guild_id or 0), target_type="channel", target_id=int(channel.id), delivery_type="public_channel", content=rendered_content, success=True)
        view = SignResponseView(self, event_id)
        self.bot.add_view(view, message_id=int(msg.id))
        await msg.edit(content=rendered_content, view=view)
        await interaction.followup.send(f"✅ 已建立簽到／回覆公告 `#{event_id}`。\n截止時間：`{_fmt_dt(payload['deadline_ts'])}`", ephemeral=True)

    async def _fetch_message_for_event(self, event: dict):
        guild = self.bot.get_guild(int(event["guild_id"]))
        if not guild:
            return None, None, None
        channel = guild.get_channel(int(event["channel_id"]))
        if not channel:
            return guild, None, None
        try:
            msg = await channel.fetch_message(int(event["message_id"]))
        except Exception:
            logging.exception("failed to fetch sign message")
            msg = None
        return guild, channel, msg

    async def _set_participant(self, event_id: int, user_id: int, status: str, emoji: str, reacted_ts: int):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO sign_participants(event_id, user_id, status, emoji, reacted_ts, updated_ts)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id, user_id) DO UPDATE SET
                    status = excluded.status,
                    emoji = excluded.emoji,
                    reacted_ts = excluded.reacted_ts,
                    updated_ts = excluded.updated_ts,
                    note = ''
                """,
                (int(event_id), int(user_id), status, emoji, int(reacted_ts), _now_ts()),
            )
            await db.commit()


    async def _close_event(self, event: dict, closed_by: int = 0) -> str:
        if not event:
            return "找不到簽到公告。"
        if event["status"] != SIGN_STATUS_OPEN:
            return "這則簽到公告已經關閉或取消。"

        expected_members = await self._expected_members(event)
        expected_ids = {int(m.id) for m in expected_members}

        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                """
                SELECT user_id, status, reacted_ts FROM sign_participants
                WHERE event_id = ? AND status IN (?, ?) AND reacted_ts > 0 AND reacted_ts <= ?
                """,
                (int(event["event_id"]), PARTICIPANT_PRESENT, PARTICIPANT_ABSENT, int(event["deadline_ts"])),
            )
            rows = await cur.fetchall()
            present_ids = {int(uid) for uid, status, ts in rows if status == PARTICIPANT_PRESENT and int(uid) in expected_ids}
            absent_ids = {int(uid) for uid, status, ts in rows if status == PARTICIPANT_ABSENT and int(uid) in expected_ids}
            absent_ids -= present_ids
            responded_ids = present_ids | absent_ids
            missing_ids = expected_ids - responded_ids

            for uid in missing_ids:
                await db.execute(
                    """
                    INSERT INTO sign_participants(event_id, user_id, status, emoji, reacted_ts, updated_ts, note)
                    VALUES (?, ?, ?, '', 0, ?, 'deadline_missing')
                    ON CONFLICT(event_id, user_id) DO UPDATE SET status = excluded.status, emoji = '', updated_ts = excluded.updated_ts, note = excluded.note
                    """,
                    (event["event_id"], uid, PARTICIPANT_MISSING, _now_ts()),
                )
                if event["record_points"] and int(event["point_delta"]) != 0:
                    await db.execute(
                        """
                        INSERT INTO point_logs(guild_id, user_id, event_id, delta, reason, created_by, created_ts)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event["guild_id"], uid, event["event_id"], int(event["point_delta"]),
                            f"未準時回覆簽到公告：{event['title']}",
                            int(closed_by or self.bot.user.id if self.bot.user else 0), _now_ts(),
                        ),
                    )

            summary = (
                f"簽到公告 `#{event['event_id']}` 已截止｜應回覆 {len(expected_ids)} 人，"
                f"會到 {len(present_ids)} 人，請假 {len(absent_ids)} 人，未回覆 {len(missing_ids)} 人。"
            )
            await db.execute(
                "UPDATE sign_events SET status = ?, closed_by = ?, closed_ts = ?, close_summary = ? WHERE event_id = ?",
                (SIGN_STATUS_CLOSED, int(closed_by or 0), _now_ts(), summary, int(event["event_id"])),
            )
            await db.commit()

        guild, channel, message = await self._fetch_message_for_event(event)
        if message:
            try:
                counts = await self._response_counts(event)
                await message.edit(
                    content=await self._render_event_content(event, counts),
                    view=SignResponseView(self, int(event["event_id"])),
                )
            except Exception:
                logging.exception("failed to update sign roster at close event=%s", event["event_id"])
        member_by_id = {m.id: m for m in expected_members}
        for uid in missing_ids:
            member = member_by_id.get(uid)
            if not member:
                continue
            if event["record_points"] and int(event["point_delta"]) != 0:
                total = await self._point_total(member.id, event["guild_id"])
                dm_text = (
                    f"你沒有在 `{_fmt_dt(event['deadline_ts'])}` 前完成簽到／回覆：**{event['title']}**。\n"
                    f"本次記 `{event['point_delta']}` 點，目前累積 `{total}` 點。\n"
                    "如有特殊原因，請聯絡幹部或管理員協助調整。"
                )
            else:
                dm_text = (
                    f"你沒有在 `{_fmt_dt(event['deadline_ts'])}` 前完成簽到／回覆：**{event['title']}**。\n"
                    "本次僅紀錄未回覆，不記點。如有特殊原因，請聯絡幹部或管理員。"
                )
            try:
                await send_audited_dm(self.bot, member, dm_text)
                await self._log_notification(source_id=event["event_id"], guild_id=event["guild_id"], target_type="user", target_id=member.id, delivery_type="dm_missing_sign", content=dm_text, success=True)
            except Exception as e:
                await self._log_notification(source_id=event["event_id"], guild_id=event["guild_id"], target_type="user", target_id=member.id, delivery_type="dm_missing_sign", content=dm_text, success=False, error_message=str(e))

        if channel:
            try:
                await channel.send(f"📌 {summary}")
            except Exception:
                logging.exception("failed to send sign close summary")
        return summary

    @tasks.loop(minutes=1)
    async def close_due_signs(self):
        now = _now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                """
                SELECT event_id, guild_id, channel_id, message_id, title, body,
                       deadline_ts, present_emoji, absent_emoji, record_points,
                       point_delta, status, created_by, created_ts, closed_by,
                       closed_ts, close_summary
                FROM sign_events
                WHERE status = ? AND deadline_ts > 0 AND deadline_ts <= ?
                ORDER BY deadline_ts ASC
                LIMIT 10
                """,
                (SIGN_STATUS_OPEN, now),
            )
            rows = await cur.fetchall()
        for row in rows:
            event = self._row_to_event(row)
            try:
                await self._close_event(event, closed_by=self.bot.user.id if self.bot.user else 0)
            except Exception:
                logging.exception("auto close sign failed: %s", event)

        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                """
                SELECT event_id, guild_id, channel_id, message_id, title, body,
                       deadline_ts, present_emoji, absent_emoji, record_points,
                       point_delta, status, created_by, created_ts, closed_by,
                       closed_ts, close_summary
                FROM sign_events
                WHERE status = ? AND deadline_ts > ? AND deadline_ts <= ?
                ORDER BY deadline_ts ASC
                """,
                (SIGN_STATUS_OPEN, now, now + SIGN_REMINDER_LEAD_SECONDS),
            )
            reminder_rows = await cur.fetchall()
        for row in reminder_rows:
            event = self._row_to_event(row)
            try:
                await self._send_sign_reminders(event, now_ts=now)
            except Exception:
                logging.exception("sign reminder failed: %s", event)

    @close_due_signs.before_loop
    async def before_close_due_signs(self):
        await self.bot.wait_until_ready()
        await self._init_tables()
        await self._register_open_views()


async def setup(bot: commands.Bot):
    await bot.add_cog(Sign(bot))
