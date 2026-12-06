# Submission source-review copy; upstream production files were not edited.
import logging
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands, tasks
from cogs.dm_audit import report_incoming_dm, send_audited_dm
from review_policy import can_review, policy_for, review_description

DB_PATH = os.getenv("DB_PATH", "data/bot.db")
TW_TZ = timezone(timedelta(hours=8))
TASK_TAG_REFRESH_VERSION = "2026-09-28-v23-persistent-submit-fix"
TASK_DM_REPORT_CHANNEL_ID = int(os.getenv("DM_REPORT_CHANNEL_ID") or "0")

STATUS_PENDING = "pending"
STATUS_IN_PROGRESS = "in_progress"
STATUS_PENDING_REVIEW = "pending_review"
STATUS_COMPLETED = "completed"
STATUS_REJECTED = "rejected"
STATUS_OVERDUE = "overdue"
STATUS_CANCELLED = "cancelled"

STATUS_TAG_NAMES = {
    STATUS_PENDING: "待確認",
    STATUS_IN_PROGRESS: "進行中",
    STATUS_PENDING_REVIEW: "待驗收",
    STATUS_COMPLETED: "已完成",
    STATUS_OVERDUE: "已逾期",
    STATUS_CANCELLED: "已取消",
}
STATUS_TAG_NAME_SET = set(STATUS_TAG_NAMES.values())


def can_edit_task_status(status: str) -> bool:
    """一般任務在驗收完成前都可編輯；完成或取消後鎖定。"""
    return status not in {STATUS_COMPLETED, STATUS_CANCELLED}


def edit_notification_recipients(*, task_type: str, assignee_id: int, workflow_owner_id: int | None = None) -> list[int]:
    """回傳任務內容異動後需要通知的成員，並去除重複。"""
    ids = [int(assignee_id)]
    if task_type == "workflow" and workflow_owner_id:
        ids.append(int(workflow_owner_id))
    return list(dict.fromkeys(ids))


def build_user_task_entries(*, user_id: int, task_rows: list[dict], workflow_step_rows: list[dict]) -> list[dict]:
    """合併一般任務與流程 Step，依實際負責人建立未完成工作清單。"""
    del user_id  # SQL 查詢已先限制負責人；保留參數讓純函式契約與查詢語意一致。
    entries = [
        dict(row)
        for row in task_rows
        if row.get("task_type") != "workflow"
        and row.get("status") not in {STATUS_PENDING, STATUS_PENDING_REVIEW}
    ]
    for step in workflow_step_rows:
        if step.get("status") in {STATUS_PENDING, "waiting", STATUS_PENDING_REVIEW, STATUS_COMPLETED, STATUS_CANCELLED}:
            continue
        entry = dict(step)
        entry["title"] = (
            f"{step.get('task_title') or '未命名流程'}｜"
            f"Step {step.get('step_order') or '?'}：{step.get('title') or '未命名階段'}"
        )
        entry["category_tag_name"] = step.get("category_tag_name") or "未分類"
        entry["task_type"] = "workflow_step"
        entry["status"] = step.get("status") or STATUS_PENDING
        entries.append(entry)
    return sorted(entries, key=lambda row: (int(row.get("deadline_ts") or 0), int(row.get("created_ts") or 0)))


def _now_ts() -> int:
    return int(time.time())


def reminder_reference_ts(task: dict) -> int:
    accepted = int(task.get("accepted_ts") or 0)
    if accepted > 0:
        return accepted
    return int(task.get("reminder_anchor_ts") or task.get("created_ts") or 0)


def _forum_id() -> int:
    value = (os.getenv("TASK_FORUM_CHANNEL_ID") or "").strip()
    if not value:
        raise RuntimeError("缺少 TASK_FORUM_CHANNEL_ID，請在 .env 設定任務論壇頻道 ID。")
    try:
        return int(value)
    except ValueError as exc:
        raise RuntimeError("TASK_FORUM_CHANNEL_ID 必須是 Discord 頻道 ID 數字。") from exc


def _reminder_hours() -> int:
    try:
        return max(1, int(os.getenv("TASK_REMINDER_HOURS", "24")))
    except ValueError:
        return 24


def _parse_reminder_value(text: str, *, multiple: bool) -> list[int]:
    raw=(text or "").strip().lower()
    if not raw: return []
    vals=[]
    for part in re.split(r"[,，、;\n]+", raw):
        part=part.strip()
        if not part: continue
        m=re.fullmatch(r"(\d+)\s*(d|天|h|小時|小时|m|分|分鐘|分钟)", part)
        if not m: raise ValueError("格式請用 7d、1d、6h、30m，或 7天、1天、6小時、30分鐘。")
        n=int(m.group(1)); u=m.group(2)
        if n<=0: raise ValueError("提醒時間必須大於 0。")
        sec=n*(86400 if u in {"d","天"} else 3600 if u in {"h","小時","小时"} else 60)
        vals.append(sec)
    vals=sorted(set(vals), reverse=True)
    if not multiple and len(vals)!=1: raise ValueError("定期提醒請只設定一個週期，例如 3d 或 12h。")
    return vals

def _human_reminder(sec: int) -> str:
    if sec%86400==0: return f"{sec//86400}天"
    if sec%3600==0: return f"{sec//3600}小時"
    return f"{sec//60}分鐘"

def _archive_delay_hours() -> int:
    try:
        return max(0, int(os.getenv("TASK_ARCHIVE_DELAY_HOURS", "24")))
    except ValueError:
        return 24


def _fmt_dt(ts: int | None) -> str:
    if not ts:
        return "未設定"
    return datetime.fromtimestamp(int(ts), TW_TZ).strftime("%Y-%m-%d %H:%M")


def _parse_tw_datetime(text: str) -> int:
    value = (text or "").strip()
    formats = (
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M",
        "%m-%d %H:%M",
        "%m/%d %H:%M",
    )
    for fmt in formats:
        try:
            dt = datetime.strptime(value, fmt)
            if "%Y" not in fmt:
                dt = dt.replace(year=datetime.now(TW_TZ).year)
            dt = dt.replace(tzinfo=TW_TZ)
            return int(dt.timestamp())
        except ValueError:
            continue
    raise ValueError("時間格式錯誤，請使用 2026-07-25 23:59 或 07-25 23:59。")


def _clip(text: str, limit: int) -> str:
    value = (text or "").strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


class RejectTaskModal(discord.ui.Modal, title="退回任務修改"):
    reason = discord.ui.TextInput(
        label="退回原因",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=800,
        placeholder="請說明需要補充或修改的地方。",
    )

    def __init__(self, cog: "Task", thread_id: int):
        super().__init__()
        self.cog = cog
        self.thread_id = int(thread_id)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.reject_task(interaction, self.thread_id, str(self.reason.value))


class TaskActionView(discord.ui.View):
    def __init__(self, cog: "Task"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="確認收到", style=discord.ButtonStyle.primary, emoji="✅", custom_id="club_task:accept")
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.accept_task(interaction)

    @discord.ui.button(label="提交完成", style=discord.ButtonStyle.success, emoji="📤", custom_id="club_task:submit")
    async def submit(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.submit_task(interaction)


class TaskSubmitOnlyView(discord.ui.View):
    def __init__(self, cog: "Task"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="提交完成", style=discord.ButtonStyle.success, emoji="📤", custom_id="club_task:submit_after_accept")
    async def submit(self, interaction: discord.Interaction, button: discord.ui.Button):
        try:
            await self.cog.submit_task(interaction)
        except Exception as exc:
            logging.exception("submit-only task button failed")
            try:
                if interaction.response.is_done():
                    await interaction.followup.send(f"❌ 提交失敗：{type(exc).__name__}: {exc}", ephemeral=True)
                else:
                    await interaction.response.send_message(f"❌ 提交失敗：{type(exc).__name__}: {exc}", ephemeral=True)
            except Exception:
                pass


class TaskReviewView(discord.ui.View):
    def __init__(self, cog: "Task"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="驗收完成", style=discord.ButtonStyle.success, emoji="✅", custom_id="club_task:approve")
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.approve_task(interaction)

    @discord.ui.button(label="退回修改", style=discord.ButtonStyle.danger, emoji="↩️", custom_id="club_task:reject")
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.channel, discord.Thread):
            return await interaction.response.send_message("這個按鈕只能在任務論壇貼文中使用。", ephemeral=True)
        await interaction.response.send_modal(RejectTaskModal(self.cog, interaction.channel.id))



class TaskEditModal(discord.ui.Modal, title="編輯任務"):
    def __init__(self, cog: "Task", task: dict, assignee_id: int, category: str):
        super().__init__()
        self.cog = cog
        self.task = task
        self.assignee_id = int(assignee_id)
        self.category = category
        self.title_input = discord.ui.TextInput(label="任務名稱", default=_clip(task.get("title", ""), 100), max_length=100)
        self.deadline_input = discord.ui.TextInput(label="截止時間", default=_fmt_dt(task.get("deadline_ts")), placeholder="2026-09-14 23:59", max_length=32)
        self.description_input = discord.ui.TextInput(label="工作內容", style=discord.TextStyle.paragraph, default=_clip(task.get("description", ""), 900), max_length=1000)
        self.deliverables_input = discord.ui.TextInput(label="交付項目（可留空）", style=discord.TextStyle.paragraph, required=False, default=_clip(task.get("deliverables", ""), 500), max_length=600)
        for item in (self.title_input, self.deadline_input, self.description_input, self.deliverables_input):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            deadline_ts = _parse_tw_datetime(str(self.deadline_input.value))
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            updated = await self.cog.update_task_from_values(
                task_id=int(self.task["task_id"]),
                edited_by=int(interaction.user.id),
                title=str(self.title_input.value),
                assignee_id=self.assignee_id,
                category=self.category,
                deadline_ts=deadline_ts,
                description=str(self.description_input.value),
                deliverables=str(self.deliverables_input.value or ""),
                reason=f"/task edit by {interaction.user}",
            )
            await interaction.followup.send(f"✅ 已更新任務：**{updated['title']}**\n{updated['thread_url']}", ephemeral=True)
        except Exception as exc:
            logging.exception("edit task failed")
            await interaction.followup.send(f"編輯任務失敗：{exc}", ephemeral=True)


class TaskEditCategorySelect(discord.ui.Select):
    def __init__(self, cog: "Task", task: dict, assignee_id: int, options: list[discord.SelectOption]):
        super().__init__(placeholder=f"目前分類：{task.get('category_tag_name') or '未分類'}", min_values=1, max_values=1, options=options[:25])
        self.cog = cog
        self.task = task
        self.assignee_id = int(assignee_id)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(TaskEditModal(self.cog, self.task, self.assignee_id, self.values[0]))


class TaskEditCategoryView(discord.ui.View):
    def __init__(self, cog: "Task", task: dict, assignee_id: int, options: list[discord.SelectOption]):
        super().__init__(timeout=180)
        self.add_item(TaskEditCategorySelect(cog, task, assignee_id, options))


class TaskEditAssigneeSelect(discord.ui.UserSelect):
    def __init__(self, cog: "Task", task: dict):
        super().__init__(placeholder="選擇更新後的負責人", min_values=1, max_values=1)
        self.cog = cog
        self.task = task

    async def callback(self, interaction: discord.Interaction):
        options = await self.cog._category_options()
        if not options:
            return await interaction.response.send_message("任務論壇目前沒有可用的分類標籤。", ephemeral=True)
        await interaction.response.send_message(
            "接著選擇任務分類：",
            view=TaskEditCategoryView(self.cog, self.task, int(self.values[0].id), options),
            ephemeral=True,
        )


class TaskEditAssigneeView(discord.ui.View):
    def __init__(self, cog: "Task", task: dict):
        super().__init__(timeout=180)
        self.add_item(TaskEditAssigneeSelect(cog, task))


class TaskCreateModal(discord.ui.Modal, title="建立一般任務"):
    def __init__(
        self,
        cog: "Task",
        assignee_id: int,
        category: str,
        reminder_mode: str = "deadline",
        *,
        use_default_reminder: bool = False,
        unaccepted_reminder_seconds: int = 0,
    ):
        super().__init__()
        self.cog = cog
        self.assignee_id = int(assignee_id)
        self.category = category
        self.reminder_mode = reminder_mode
        self.use_default_reminder = bool(use_default_reminder)
        self.unaccepted_reminder_seconds = int(unaccepted_reminder_seconds or 0)

        self.title_input = discord.ui.TextInput(
            label="任務名稱", placeholder="例如：完成社慶海報", max_length=80
        )
        self.deadline_input = discord.ui.TextInput(
            label="截止時間", placeholder="2026-09-30 23:59", max_length=32
        )
        self.description_input = discord.ui.TextInput(
            label="工作內容",
            style=discord.TextStyle.paragraph,
            placeholder="請簡要說明要完成的工作",
            max_length=1000,
        )
        self.deliverables_input = discord.ui.TextInput(
            label="交付項目（可留空）",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=600,
        )

        for item in (
            self.title_input,
            self.deadline_input,
            self.description_input,
            self.deliverables_input,
        ):
            self.add_item(item)

        # 只有「自訂截止前提醒」或「定期提醒」才顯示第 5 格。
        # 使用預設與不提醒都不需要多一個無意義欄位。
        self.reminder_input = None
        if reminder_mode == "deadline" and not self.use_default_reminder:
            self.reminder_input = discord.ui.TextInput(
                label="截止前多久提醒（可多筆）",
                placeholder="例如：7天, 1天, 6小時",
                required=True,
                max_length=160,
            )
            self.add_item(self.reminder_input)
        elif reminder_mode == "recurring":
            self.reminder_input = discord.ui.TextInput(
                label="每隔多久提醒一次",
                placeholder="例如：3天 或 12小時（最低1小時）",
                required=True,
                max_length=160,
            )
            self.add_item(self.reminder_input)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            deadline_ts = _parse_tw_datetime(str(self.deadline_input.value))
            if deadline_ts <= _now_ts():
                raise ValueError("截止時間必須晚於現在。")

            raw_reminder = (
                str(self.reminder_input.value or "").strip()
                if self.reminder_input is not None else ""
            )

            if self.reminder_mode == "deadline":
                if self.use_default_reminder:
                    before = [86400]
                else:
                    before = _parse_reminder_value(raw_reminder, multiple=True)
                interval = 0
            elif self.reminder_mode == "recurring":
                vals = _parse_reminder_value(raw_reminder, multiple=False)
                interval = int(vals[0])
                if interval < 3600:
                    raise ValueError("定期提醒最低間隔為 1 小時。")
                before = []
            else:
                before, interval = [], 0
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        try:
            thread = await self.cog.create_task_from_values(
                guild_id=int(interaction.guild_id or 0),
                creator_id=int(interaction.user.id),
                title=str(self.title_input.value),
                assignee_id=self.assignee_id,
                category=self.category,
                deadline_ts=int(deadline_ts),
                description=str(self.description_input.value),
                deliverables=str(self.deliverables_input.value or ""),
                reminder_mode=self.reminder_mode,
                reminder_before_seconds=before,
                reminder_interval_seconds=interval,
                unaccepted_reminder_seconds=self.unaccepted_reminder_seconds,
                reason=f"任務由 {interaction.user} 透過建立視窗建立",
            )
            await interaction.followup.send(
                f"✅ 已建立任務貼文：{thread.mention}", ephemeral=True
            )
        except Exception as exc:
            logging.exception("create task modal failed")
            await interaction.followup.send(f"建立任務失敗：{exc}", ephemeral=True)


class TaskCreateReminderView(discord.ui.View):
    def __init__(self, cog: "Task", assignee_id: int, category: str, unaccepted_reminder_seconds: int = 0):
        super().__init__(timeout=180)
        self.cog, self.assignee_id, self.category = cog, int(assignee_id), category
        self.unaccepted_reminder_seconds = int(unaccepted_reminder_seconds or 0)

    @discord.ui.button(label="設定截止前提醒", style=discord.ButtonStyle.primary, emoji="⏰")
    async def deadline_mode(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            TaskCreateModal(
                self.cog, self.assignee_id, self.category,
                "deadline", use_default_reminder=False, unaccepted_reminder_seconds=self.unaccepted_reminder_seconds,
            )
        )

    @discord.ui.button(label="定期提醒", style=discord.ButtonStyle.secondary, emoji="🔁")
    async def recurring_mode(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            TaskCreateModal(self.cog, self.assignee_id, self.category, "recurring", unaccepted_reminder_seconds=self.unaccepted_reminder_seconds)
        )

    @discord.ui.button(label="使用預設（1天前）", style=discord.ButtonStyle.success, emoji="✅")
    async def default_mode(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            TaskCreateModal(
                self.cog, self.assignee_id, self.category,
                "deadline", use_default_reminder=True, unaccepted_reminder_seconds=self.unaccepted_reminder_seconds,
            )
        )

    @discord.ui.button(label="不提醒", style=discord.ButtonStyle.secondary, emoji="🔕")
    async def none_mode(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            TaskCreateModal(self.cog, self.assignee_id, self.category, "none", unaccepted_reminder_seconds=self.unaccepted_reminder_seconds)
        )


class TaskUnacceptedDaysModal(discord.ui.Modal, title="未確認收到自動提醒"):
    def __init__(self,cog,assignee_id,category):
        super().__init__();self.cog=cog;self.assignee_id=int(assignee_id);self.category=category
        self.value=discord.ui.TextInput(label="發任務後多久未確認提醒一次",placeholder="例如 2d、3天、12h",max_length=32);self.add_item(self.value)
    async def on_submit(self,interaction):
        try:
            sec=int(_parse_reminder_value(str(self.value.value),multiple=False)[0])
            if sec<3600:raise ValueError("未確認提醒最低 1 小時。")
        except ValueError as e:return await interaction.response.send_message(str(e),ephemeral=True)
        await interaction.response.send_message("🔔 接著設定任務本身的提醒方式：",view=TaskCreateReminderView(self.cog,self.assignee_id,self.category,sec),ephemeral=True)

class TaskUnacceptedSetupView(discord.ui.View):
    def __init__(self,cog,assignee_id,category):super().__init__(timeout=180);self.cog=cog;self.assignee_id=int(assignee_id);self.category=category
    @discord.ui.button(label="設定未確認提醒",emoji="📬",style=discord.ButtonStyle.primary)
    async def set_delay(self,interaction,button):await interaction.response.send_modal(TaskUnacceptedDaysModal(self.cog,self.assignee_id,self.category))
    @discord.ui.button(label="不設定",emoji="➡️",style=discord.ButtonStyle.secondary)
    async def skip(self,interaction,button):await interaction.response.send_message("🔔 接著設定任務本身的提醒方式：",view=TaskCreateReminderView(self.cog,self.assignee_id,self.category,0),ephemeral=True)

class TaskCreateCategorySelect(discord.ui.Select):
    def __init__(self, cog: "Task", assignee_id: int, options: list[discord.SelectOption]):
        super().__init__(placeholder="請選擇任務分類", min_values=1, max_values=1, options=options[:25])
        self.cog, self.assignee_id = cog, int(assignee_id)
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            "📬 **未確認收到提醒**｜設定發任務後多久仍未確認時，自動再私訊一次。",
            view=TaskUnacceptedSetupView(self.cog,self.assignee_id,self.values[0]), ephemeral=True,
        )

class TaskCreateCategoryView(discord.ui.View):
    def __init__(self, cog: "Task", assignee_id: int, options: list[discord.SelectOption]):
        super().__init__(timeout=180)
        self.add_item(TaskCreateCategorySelect(cog, assignee_id, options))

class TaskCreateAssigneeSelect(discord.ui.UserSelect):
    def __init__(self, cog: "Task"):
        super().__init__(placeholder="請選擇任務負責人", min_values=1, max_values=1)
        self.cog = cog
    async def callback(self, interaction: discord.Interaction):
        selected = self.values[0]
        if getattr(selected, "bot", False):
            return await interaction.response.send_message("不能把任務指派給 Bot。", ephemeral=True)
        options = await self.cog._category_options()
        if not options:
            return await interaction.response.send_message("任務論壇目前沒有可用的分類標籤。", ephemeral=True)
        await interaction.response.send_message("接著選擇任務分類：", view=TaskCreateCategoryView(self.cog, int(selected.id), options), ephemeral=True)

class TaskCreateAssigneeView(discord.ui.View):
    def __init__(self, cog: "Task"):
        super().__init__(timeout=180)
        self.add_item(TaskCreateAssigneeSelect(cog))


class UnacceptedReminderSelect(discord.ui.Select):
    def __init__(self,cog,items):
        opts=[]
        for x in items[:25]:
            label=(f"一般｜{x['title']}" if x['kind']=='task' else f"流程 Step {x['step_order']}｜{x['title']}")[:100]
            opts.append(discord.SelectOption(label=label,value=f"{x['kind']}:{x['id']}",description=f"負責人 ID {x['assignee_id']}"[:100]))
        super().__init__(placeholder="選擇尚未確認收到的工作",min_values=1,max_values=1,options=opts);self.cog=cog
    async def callback(self,interaction):await self.cog.send_manual_unaccepted(interaction,self.values[0])
class UnacceptedReminderView(discord.ui.View):
    def __init__(self,cog,items):super().__init__(timeout=180);self.add_item(UnacceptedReminderSelect(cog,items))

class Task(commands.Cog):
    task_group = app_commands.Group(name="task", description="社團工作提醒系統")

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.task_watcher.start()

    def wake_task_watcher(self):
        if self.task_watcher.is_running():
            self.task_watcher.restart()

    async def cog_load(self):
        await self._init_tables()
        self.bot.add_view(TaskActionView(self))
        self.bot.add_view(TaskSubmitOnlyView(self))
        self.bot.add_view(TaskReviewView(self))

    def cog_unload(self):
        self.task_watcher.cancel()

    async def _init_tables(self):
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS club_tasks (
                    task_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    forum_channel_id INTEGER NOT NULL,
                    thread_id INTEGER NOT NULL DEFAULT 0,
                    starter_message_id INTEGER NOT NULL DEFAULT 0,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    deliverables TEXT NOT NULL DEFAULT '',
                    category_tag_name TEXT NOT NULL DEFAULT '',
                    assignee_id INTEGER NOT NULL,
                    creator_id INTEGER NOT NULL,
                    deadline_ts INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_ts INTEGER NOT NULL DEFAULT 0,
                    accepted_ts INTEGER NOT NULL DEFAULT 0,
                    submitted_ts INTEGER NOT NULL DEFAULT 0,
                    completed_ts INTEGER NOT NULL DEFAULT 0,
                    reviewed_by INTEGER NOT NULL DEFAULT 0,
                    review_note TEXT NOT NULL DEFAULT '',
                    reminder_sent INTEGER NOT NULL DEFAULT 0,
                    overdue_notified INTEGER NOT NULL DEFAULT 0,
                    archived_ts INTEGER NOT NULL DEFAULT 0,
                    deleted_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_club_tasks_thread ON club_tasks(thread_id)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_club_tasks_assignee_status ON club_tasks(assignee_id, status)")
            cur = await db.execute("PRAGMA table_info(club_tasks)")
            task_columns = {row[1] for row in await cur.fetchall()}
            if "deleted_ts" not in task_columns:
                await db.execute("ALTER TABLE club_tasks ADD COLUMN deleted_ts INTEGER NOT NULL DEFAULT 0")
            for column, ddl in {
                "task_type": "TEXT NOT NULL DEFAULT 'single'",
                "current_step_id": "INTEGER NOT NULL DEFAULT 0",
                "reminder_mode": "TEXT NOT NULL DEFAULT 'deadline'",
                "reminder_before_json": "TEXT NOT NULL DEFAULT '[86400]'",
                "reminder_interval_seconds": "INTEGER NOT NULL DEFAULT 0",
                "reminder_last_sent_ts": "INTEGER NOT NULL DEFAULT 0",
                "reminder_anchor_ts": "INTEGER NOT NULL DEFAULT 0",
                "unaccepted_reminder_seconds": "INTEGER NOT NULL DEFAULT 0",
                "unaccepted_reminder_sent": "INTEGER NOT NULL DEFAULT 0",
            }.items():
                if column not in task_columns:
                    await db.execute(f"ALTER TABLE club_tasks ADD COLUMN {column} {ddl}")
            await db.execute("""CREATE TABLE IF NOT EXISTS task_reminder_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL, reminder_key TEXT NOT NULL,
                scheduled_ts INTEGER NOT NULL DEFAULT 0, sent_ts INTEGER NOT NULL DEFAULT 0, success INTEGER NOT NULL DEFAULT 0,
                error_message TEXT NOT NULL DEFAULT '', UNIQUE(task_id, reminder_key))""")
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS task_manual_reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL,
                    thread_id INTEGER NOT NULL,
                    assignee_id INTEGER NOT NULL,
                    sent_by INTEGER NOT NULL,
                    message TEXT NOT NULL DEFAULT '',
                    success INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT NOT NULL DEFAULT '',
                    created_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS task_edit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL,
                    edited_by INTEGER NOT NULL,
                    old_data TEXT NOT NULL DEFAULT '',
                    new_data TEXT NOT NULL DEFAULT '',
                    created_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS dm_command_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    command_name TEXT NOT NULL DEFAULT '',
                    raw_content TEXT NOT NULL DEFAULT '',
                    response_text TEXT NOT NULL DEFAULT '',
                    success INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT NOT NULL DEFAULT '',
                    created_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.commit()

    def _is_admin(self, interaction: discord.Interaction) -> bool:
        perms = getattr(interaction.user, "guild_permissions", None)
        return bool(perms and perms.manage_guild)

    async def _forum(self, *, force_refresh: bool = False) -> discord.ForumChannel:
        channel_id = _forum_id()
        cached = self.bot.get_channel(channel_id)

        if not force_refresh and isinstance(cached, discord.ForumChannel):
            return cached

        # 強制向 Discord API 重新取得論壇資料，讓新增／刪除標籤後不必重啟 Bot。
        try:
            fetched = await self.bot.fetch_channel(channel_id)
            if isinstance(fetched, discord.ForumChannel):
                return fetched
        except Exception:
            logging.exception("failed to refresh task forum with fetch_channel")

        # API 單頻道讀取失敗時，再以完整伺服器頻道清單作為備援。
        guild = cached.guild if isinstance(cached, discord.abc.GuildChannel) else None
        if guild is not None:
            try:
                channels = await guild.fetch_channels()
                refreshed = discord.utils.get(channels, id=channel_id)
                if isinstance(refreshed, discord.ForumChannel):
                    return refreshed
            except Exception:
                logging.exception("failed to refresh task forum with fetch_channels")

        if isinstance(cached, discord.ForumChannel):
            return cached
        raise RuntimeError("TASK_FORUM_CHANNEL_ID 指向的不是論壇頻道，或 Bot 無法讀取該頻道。")

    async def _status_tags(self, forum: discord.ForumChannel) -> dict[str, discord.ForumTag]:
        tags = {tag.name: tag for tag in forum.available_tags}
        for status, name in STATUS_TAG_NAMES.items():
            if name not in tags:
                try:
                    created = await forum.create_tag(name=name, reason="任務系統自動建立狀態標籤")
                    tags[name] = created
                except Exception as exc:
                    raise RuntimeError(
                        f"論壇缺少「{name}」標籤，且 Bot 無法自動建立。請確認 Bot 有管理頻道權限。"
                    ) from exc
        return {status: tags[name] for status, name in STATUS_TAG_NAMES.items()}

    async def _category_tag(self, forum: discord.ForumChannel, name: str) -> discord.ForumTag:
        target = (name or "").strip()
        for tag in forum.available_tags:
            if tag.name == target and tag.name not in STATUS_TAG_NAME_SET:
                return tag
        raise ValueError(f"找不到論壇分類標籤「{target}」。請先在 Discord 論壇設定中新增。")

    async def category_autocomplete(self, interaction: discord.Interaction, current: str):
        try:
            forum = await self._forum(force_refresh=True)
            all_tag_names = [tag.name for tag in forum.available_tags]
            logging.info(
                "task category autocomplete version=%s forum_id=%s tags=%s",
                TASK_TAG_REFRESH_VERSION,
                forum.id,
                all_tag_names,
            )

            keyword = (current or "").strip().casefold()
            choices = []
            for tag in forum.available_tags:
                if tag.name in STATUS_TAG_NAME_SET:
                    continue
                if keyword and keyword not in tag.name.casefold():
                    continue
                choices.append(app_commands.Choice(name=tag.name, value=tag.name))
                if len(choices) >= 25:
                    break
            return choices
        except Exception:
            logging.exception("task category autocomplete failed")
            return []

    def _post_content(
        self,
        *,
        title: str,
        assignee_id: int,
        creator_id: int,
        deadline_ts: int,
        description: str,
        deliverables: str,
        status: str = STATUS_PENDING,
    ) -> str:
        has_deliverables = bool((deliverables or "").strip())
        delivery_text = deliverables.strip() if has_deliverables else "無"
        status_text = {
            STATUS_PENDING: "待確認",
            STATUS_IN_PROGRESS: "進行中",
            STATUS_PENDING_REVIEW: "待驗收",
            STATUS_COMPLETED: "已完成",
            STATUS_REJECTED: "已退回修改",
            STATUS_OVERDUE: "已逾期",
            STATUS_CANCELLED: "已取消",
        }.get(status, status)
        finish_instruction = (
            "完成後請在本貼文附上成果，再按「提交完成」。"
            if has_deliverables
            else "工作完成後按「提交完成」回報即可。"
        )
        if status == STATUS_PENDING_REVIEW:
            finish_instruction = f"已提交成果，等待{review_description(policy_for(self.bot))}驗收。"
        elif status == STATUS_COMPLETED:
            finish_instruction = "任務已驗收完成。"
        elif status == STATUS_CANCELLED:
            finish_instruction = "任務已取消。"
        elif status == STATUS_REJECTED:
            finish_instruction = "請依退回原因修改成果，完成後再按「提交完成」。"
        return (
            f"## 📌 {title.strip()}\n"
            f"**負責人**：<@{assignee_id}>\n"
            f"**下任務／驗收者**：<@{creator_id}>\n"
            f"**截止時間**：`{_fmt_dt(deadline_ts)}`\n"
            f"**工作內容**：{description.strip()}\n"
            f"**交付項目**：{delivery_text}\n"
            f"**目前狀態**：{status_text}\n"
            f"{finish_instruction}"
        )

    async def _log_dm_command(self, *, user_id: int, command_name: str, raw_content: str, response_text: str, success: bool, error_message: str = ""):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO dm_command_logs(user_id, command_name, raw_content, response_text, success, error_message, created_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (int(user_id), command_name, _clip(raw_content, 1500), _clip(response_text, 2000), 1 if success else 0, _clip(error_message, 500), _now_ts()),
            )
            await db.commit()

    async def _send_task_dm_report(self, *, user_id: int, raw_content: str, response_text: str, success: bool, error_message: str = ""):
        if not TASK_DM_REPORT_CHANNEL_ID:
            return
        channel = self.bot.get_channel(TASK_DM_REPORT_CHANNEL_ID)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(TASK_DM_REPORT_CHANNEL_ID)
            except Exception:
                logging.exception("TASK_DM_REPORT_CHANNEL_ID not found: %s", TASK_DM_REPORT_CHANNEL_ID)
                return
        status = "成功" if success else "失敗"
        report = (
            "📋 **私訊任務查詢紀錄**\n"
            f"使用者：<@{int(user_id)}> (`{int(user_id)}`)\n"
            f"時間：`{_fmt_dt(_now_ts())}`\n"
            f"輸入：{_clip(raw_content, 300)}\n"
            f"結果：`{status}`\n"
            f"回覆：\n{_clip(response_text or error_message or '（無）', 1200)}"
        )
        try:
            await channel.send(report)
        except Exception:
            logging.exception("failed to send task DM report")

    async def _task_by_thread(self, thread_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM club_tasks WHERE thread_id = ?", (int(thread_id),))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def _active_tasks_for_user(self, user_id: int):
        active = (STATUS_IN_PROGRESS, STATUS_REJECTED, STATUS_OVERDUE)
        placeholders = ",".join("?" for _ in active)
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                f"""
                SELECT * FROM club_tasks
                WHERE assignee_id = ? AND status IN ({placeholders})
                  AND COALESCE(task_type, 'single') != 'workflow'
                ORDER BY deadline_ts ASC, created_ts ASC
                """,
                (int(user_id), *active),
            )
            task_rows = [dict(row) for row in await cur.fetchall()]

            cur = await db.execute(
                """
                SELECT
                    s.*,
                    t.guild_id,
                    t.thread_id,
                    t.category_tag_name,
                    t.title AS task_title
                FROM club_task_steps AS s
                JOIN club_tasks AS t ON t.task_id = s.task_id
                WHERE s.assignee_id = ?
                  AND COALESCE(t.task_type, 'single') = 'workflow'
                  AND t.status NOT IN ('completed', 'cancelled')
                  AND s.status NOT IN ('pending', 'waiting', 'pending_review', 'completed', 'cancelled')
                ORDER BY s.deadline_ts ASC, s.created_ts ASC
                """,
                (int(user_id),),
            )
            workflow_step_rows = [dict(row) for row in await cur.fetchall()]

        return build_user_task_entries(
            user_id=int(user_id),
            task_rows=task_rows,
            workflow_step_rows=workflow_step_rows,
        )


    async def overdue_task_autocomplete(self, interaction: discord.Interaction, current: str):
        """列出可由目前使用者追蹤的逾期任務。"""
        keyword = (current or "").strip().casefold()
        try:
            async with aiosqlite.connect(DB_PATH) as db:
                db.row_factory = aiosqlite.Row
                if self._is_admin(interaction):
                    cur = await db.execute(
                        """
                        SELECT task_id, title, assignee_id, deadline_ts
                        FROM club_tasks
                        WHERE status = ?
                        ORDER BY deadline_ts ASC
                        LIMIT 50
                        """,
                        (STATUS_OVERDUE,),
                    )
                else:
                    cur = await db.execute(
                        """
                        SELECT task_id, title, assignee_id, deadline_ts
                        FROM club_tasks
                        WHERE status = ? AND creator_id = ?
                        ORDER BY deadline_ts ASC
                        LIMIT 50
                        """,
                        (STATUS_OVERDUE, int(interaction.user.id)),
                    )
                rows = await cur.fetchall()

            choices = []
            for row in rows:
                label = f"#{row['task_id']}｜{row['title']}｜{_fmt_dt(row['deadline_ts'])}"
                if keyword and keyword not in label.casefold():
                    continue
                choices.append(app_commands.Choice(name=_clip(label, 100), value=str(row["task_id"])))
                if len(choices) >= 25:
                    break
            return choices
        except Exception:
            logging.exception("overdue task autocomplete failed")
            return []

    async def _task_by_id(self, task_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM club_tasks WHERE task_id = ?", (int(task_id),))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def _log_manual_reminder(self, *, task: dict, sent_by: int, message: str, success: bool, error_message: str = ""):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO task_manual_reminders(
                    task_id, thread_id, assignee_id, sent_by, message,
                    success, error_message, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(task["task_id"]), int(task["thread_id"]), int(task["assignee_id"]),
                    int(sent_by), _clip(message, 1000), 1 if success else 0,
                    _clip(error_message, 500), _now_ts(),
                ),
            )
            await db.commit()

    async def _set_status_tag(self, thread: discord.Thread, status: str):
        forum = await self._forum()
        status_tags = await self._status_tags(forum)
        existing = list(thread.applied_tags)
        kept = [tag for tag in existing if tag.name not in STATUS_TAG_NAME_SET]
        target = status_tags[status]
        await thread.edit(applied_tags=kept + [target])

    async def _edit_starter_view(self, task: dict, view: discord.ui.View | None):
        thread = self.bot.get_channel(int(task["thread_id"]))
        if not isinstance(thread, discord.Thread):
            try:
                thread = await self.bot.fetch_channel(int(task["thread_id"]))
            except Exception:
                return
        try:
            current = await self._task_by_thread(int(task['thread_id']))
            if current is None:
                return
            message = await thread.fetch_message(int(task["starter_message_id"]))
            kwargs = {'view': view}
            # Workflow starter content is maintained by TaskWorkflow.
            if (current.get('task_type') or 'single') != 'workflow':
                kwargs.update(content=self._post_content(
                    title=current['title'], assignee_id=int(current['assignee_id']),
                    creator_id=int(current['creator_id']), deadline_ts=int(current['deadline_ts']),
                    description=current['description'], deliverables=current['deliverables'],
                    status=current['status']) + f"\n**提醒設定**：{self._task_reminder_text(current)}",
                    allowed_mentions=discord.AllowedMentions.none())
            await message.edit(**kwargs)
        except Exception:
            logging.exception("failed to edit task starter view: %s", task.get("task_id"))


    async def _category_options(self) -> list[discord.SelectOption]:
        forum = await self._forum(force_refresh=True)
        options = []
        for tag in forum.available_tags:
            if tag.name in STATUS_TAG_NAME_SET:
                continue
            options.append(discord.SelectOption(label=_clip(tag.name, 100), value=tag.name))
            if len(options) >= 25:
                break
        return options

    async def _task_thread(self, task: dict) -> discord.Thread:
        thread = self.bot.get_channel(int(task["thread_id"]))
        if not isinstance(thread, discord.Thread):
            thread = await self.bot.fetch_channel(int(task["thread_id"]))
        if not isinstance(thread, discord.Thread):
            raise RuntimeError("找不到任務論壇貼文。")
        return thread

    async def _sync_task_thread(self, task: dict) -> discord.Thread:
        thread = await self._task_thread(task)
        forum = await self._forum(force_refresh=True)
        status_tags = await self._status_tags(forum)
        category_tag = await self._category_tag(forum, task["category_tag_name"])
        deadline_short = datetime.fromtimestamp(int(task["deadline_ts"]), TW_TZ).strftime("%m/%d")
        thread_name = _clip(f"【{category_tag.name}｜{deadline_short}】{task['title']}", 100)
        applied = [category_tag]
        status_tag = status_tags.get(task["status"])
        if status_tag:
            applied.append(status_tag)
        await thread.edit(name=thread_name, applied_tags=applied, reason="任務資料更新同步")

        starter = await thread.fetch_message(int(task["starter_message_id"]))
        view = None
        if task["status"] in {STATUS_PENDING, STATUS_IN_PROGRESS, STATUS_REJECTED, STATUS_OVERDUE}:
            view = TaskActionView(self)
        await starter.edit(
            content=self._post_content(
                title=task["title"],
                assignee_id=int(task["assignee_id"]),
                creator_id=int(task["creator_id"]),
                deadline_ts=int(task["deadline_ts"]),
                description=task["description"],
                deliverables=task["deliverables"],
                status=task["status"],
            ) + f"\n**提醒設定**：{self._task_reminder_text(task)}",
            view=view,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
        return thread


    def _task_reminder_text(self, task: dict) -> str:
        mode=(task.get("reminder_mode") or "deadline").lower()
        if mode=="none": return "不提醒"
        if mode=="recurring": return f"每 {_human_reminder(int(task.get('reminder_interval_seconds') or 0))} 提醒一次"
        try: vals=[int(x) for x in json.loads(task.get("reminder_before_json") or "[86400]")]
        except Exception: vals=[86400]
        return "截止前 " + "、".join(_human_reminder(x) for x in vals)

    async def _set_reminder_config(self, task_id:int, mode:str, before:list[int], interval:int):
        now=_now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE club_tasks SET reminder_mode=?, reminder_before_json=?, reminder_interval_seconds=?, reminder_last_sent_ts=0, reminder_anchor_ts=CASE WHEN reminder_anchor_ts>0 THEN reminder_anchor_ts ELSE ? END, reminder_sent=0 WHERE task_id=?",
                (mode,json.dumps(before),int(interval),now,int(task_id)))
            await db.execute("DELETE FROM task_reminder_events WHERE task_id=?",(int(task_id),))
            await db.commit()
        self.wake_task_watcher()

    async def _feed_task_learning(
        self,
        *,
        task: dict,
        source: str,
        actor_id: int,
        previous_task: dict | None = None,
    ):
        """把正式任務的最終內容回饋給 task_detect 的本地學習模組。
        這不會修改 Groq 模型權重；會寫入 SQLite，並在後續分析時作為伺服器範例提供給 Groq。
        """
        detect = self.bot.get_cog("TaskDetect")
        if not detect or not hasattr(detect, "record_formal_task_learning"):
            return
        try:
            await detect.record_formal_task_learning(
                task=task,
                source=source,
                actor_id=int(actor_id or 0),
                previous_task=previous_task,
            )
        except Exception:
            logging.exception("failed to feed formal task learning to TaskDetect")

    async def update_task_from_values(
        self,
        *,
        task_id: int,
        edited_by: int,
        title: str,
        assignee_id: int,
        category: str,
        deadline_ts: int,
        description: str,
        deliverables: str = "",
        reason: str = "",
    ) -> dict:
        """正式任務唯一更新入口；/task edit 與 task_detect 共用，資料庫即為偵測器的任務記憶來源。"""
        task = await self._task_by_id(int(task_id))
        if not task:
            raise RuntimeError("找不到指定任務。")
        if not can_edit_task_status(task["status"]):
            raise RuntimeError("已完成或已取消的任務不可直接編輯。")

        guild = self.bot.get_guild(int(task["guild_id"]))
        editor = guild.get_member(int(edited_by)) if guild else None
        if int(edited_by) != int(task["creator_id"]) and not (editor and editor.guild_permissions.manage_guild):
            raise PermissionError("只有下任務的人或管理員可以編輯任務。")
        if guild is None:
            raise RuntimeError("找不到任務所屬伺服器。")

        assignee = guild.get_member(int(assignee_id))
        if assignee is None:
            assignee = await guild.fetch_member(int(assignee_id))
        if assignee.bot:
            raise ValueError("不能把任務指派給 Bot。")

        forum = await self._forum(force_refresh=True)
        await self._category_tag(forum, category)  # 分類只能使用論壇現有標籤。
        if int(deadline_ts) <= _now_ts():
            raise ValueError("截止時間必須晚於現在。")

        title_clean = _clip(title, 80)
        desc_clean = _clip(description, 1800)
        deliverables_clean = _clip(deliverables, 1000)
        category_clean = category.strip()
        deadline_changed = int(task["deadline_ts"]) != int(deadline_ts)
        old_assignee = int(task["assignee_id"])

        old_snapshot = {
            "title": task["title"],
            "assignee_id": old_assignee,
            "category": task["category_tag_name"],
            "deadline_ts": int(task["deadline_ts"]),
            "description": task["description"],
            "deliverables": task["deliverables"],
            "status": task["status"],
        }

        new_status = task["status"]
        if deadline_changed and task["status"] == STATUS_OVERDUE:
            new_status = STATUS_IN_PROGRESS if int(task.get("accepted_ts") or 0) else STATUS_PENDING

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                UPDATE club_tasks SET
                    title=?, assignee_id=?, category_tag_name=?, deadline_ts=?,
                    description=?, deliverables=?, status=?,
                    reminder_sent=CASE WHEN ?=1 THEN 0 ELSE reminder_sent END,
                    overdue_notified=CASE WHEN ?=1 THEN 0 ELSE overdue_notified END
                WHERE task_id=?
                """,
                (
                    title_clean, int(assignee_id), category_clean, int(deadline_ts),
                    desc_clean, deliverables_clean, new_status,
                    1 if deadline_changed else 0,
                    1 if deadline_changed else 0,
                    int(task_id),
                ),
            )
            if deadline_changed:
                await db.execute("DELETE FROM task_reminder_events WHERE task_id=?", (int(task_id),))
                await db.execute("UPDATE club_tasks SET reminder_last_sent_ts=0 WHERE task_id=?", (int(task_id),))
            await db.commit()
        self.wake_task_watcher()

        updated = await self._task_by_id(int(task_id))
        new_snapshot = {
            "title": updated["title"],
            "assignee_id": int(updated["assignee_id"]),
            "category": updated["category_tag_name"],
            "deadline_ts": int(updated["deadline_ts"]),
            "description": updated["description"],
            "deliverables": updated["deliverables"],
            "status": updated["status"],
        }
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO task_edit_logs(task_id, edited_by, old_data, new_data, created_ts) VALUES (?, ?, ?, ?, ?)",
                (
                    int(task_id), int(edited_by),
                    json.dumps(old_snapshot, ensure_ascii=False),
                    json.dumps(new_snapshot, ensure_ascii=False),
                    _now_ts(),
                ),
            )
            await db.commit()

        thread = await self._sync_task_thread(updated)
        updated["thread_url"] = thread.jump_url
        await self._feed_task_learning(
            task=updated,
            source="task_edit",
            actor_id=int(edited_by),
            previous_task=task,
        )

        changes = []
        if old_snapshot["title"] != new_snapshot["title"]:
            changes.append(f"名稱：{old_snapshot['title']} → {new_snapshot['title']}")
        if old_snapshot["assignee_id"] != new_snapshot["assignee_id"]:
            changes.append(f"負責人：<@{old_snapshot['assignee_id']}> → <@{new_snapshot['assignee_id']}>")
        if old_snapshot["category"] != new_snapshot["category"]:
            changes.append(f"分類：{old_snapshot['category']} → {new_snapshot['category']}")
        if old_snapshot["deadline_ts"] != new_snapshot["deadline_ts"]:
            changes.append(f"期限：{_fmt_dt(old_snapshot['deadline_ts'])} → {_fmt_dt(new_snapshot['deadline_ts'])}")
        if old_snapshot["description"] != new_snapshot["description"]:
            changes.append("工作內容已更新")
        if old_snapshot["deliverables"] != new_snapshot["deliverables"]:
            changes.append("交付項目已更新")

        if changes:
            try:
                await thread.send(
                    "✏️ **任務資料已更新**：" + "；".join(changes),
                    allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
                )
            except Exception:
                pass

        try:
            if old_assignee != int(assignee_id):
                old_member = guild.get_member(old_assignee)
                if old_member:
                    await send_audited_dm(self.bot, old_member, f"ℹ️ 任務 **{old_snapshot['title']}** 已改由其他成員負責。\n{thread.jump_url}")
            if changes:
                change_text = "；".join(changes)
                for recipient_id in edit_notification_recipients(
                    task_type="single", assignee_id=int(assignee_id)
                ):
                    recipient = guild.get_member(recipient_id)
                    if recipient is None:
                        recipient = await guild.fetch_member(recipient_id)
                    await send_audited_dm(self.bot, recipient,
                        f"✏️ 任務 **{updated['title']}** 已更新\n"
                        f"異動內容：{change_text}\n{thread.jump_url}"
                    )
        except Exception:
            pass

        return updated

    async def _send_initial_task_dm(self, row):
        try:
            user=self.bot.get_user(int(row["assignee_id"])) or await self.bot.fetch_user(int(row["assignee_id"]))
            thread=await self._task_thread(row)
            await send_audited_dm(self.bot, user, "📌 你收到一項新任務\n"+f"**{row['title']}**\n"+f"期限：`{_fmt_dt(row['deadline_ts'])}`\n"+f"請前往貼文確認收到：{thread.jump_url}\n\n"+"私訊我輸入 `!tasks` 可查看目前負責的工作。")
            return True
        except Exception:
            logging.exception("send initial task dm failed");return False

    async def create_task_from_values(
        self,
        *,
        guild_id: int,
        creator_id: int,
        title: str,
        assignee_id: int,
        category: str,
        deadline_ts: int,
        description: str,
        deliverables: str = "",
        reminder_mode: str = "deadline",
        reminder_before_seconds: list[int] | None = None,
        reminder_interval_seconds: int = 0,
        unaccepted_reminder_seconds: int = 0,
        reason: str = "",
    ) -> discord.Thread:
        """共用正式任務建立入口，供 /task create 與 task_detect 使用。"""
        guild = self.bot.get_guild(int(guild_id))
        if guild is None:
            raise RuntimeError("找不到任務所屬伺服器。")

        assignee = guild.get_member(int(assignee_id))
        if assignee is None:
            try:
                assignee = await guild.fetch_member(int(assignee_id))
            except Exception as exc:
                raise RuntimeError("找不到指定的任務負責人。") from exc
        if assignee.bot:
            raise ValueError("不能把任務指派給 Bot。")
        if int(deadline_ts) <= _now_ts():
            raise ValueError("截止時間必須晚於現在。")
        reminder_mode = (reminder_mode or "deadline").strip().lower()
        if reminder_mode not in {"deadline", "recurring", "none"}:
            raise ValueError("提醒模式無效。")
        reminder_before_seconds = [int(x) for x in (reminder_before_seconds or ([86400] if reminder_mode == "deadline" else [])) if int(x) > 0]
        if reminder_mode == "deadline" and not reminder_before_seconds:
            reminder_before_seconds = [86400]
        if reminder_mode == "recurring" and int(reminder_interval_seconds or 0) < 3600:
            raise ValueError("定期提醒最低間隔為 1 小時。")

        forum = await self._forum(force_refresh=True)
        if int(forum.guild.id) != int(guild_id):
            raise RuntimeError("TASK_FORUM_CHANNEL_ID 不屬於指定伺服器。")
        status_tags = await self._status_tags(forum)
        category_tag = await self._category_tag(forum, category)

        title_clean = _clip(title, 80)
        description_clean = _clip(description, 1800)
        deliverables_clean = _clip(deliverables, 1000)
        deadline_short = datetime.fromtimestamp(int(deadline_ts), TW_TZ).strftime("%m/%d")
        thread_name = _clip(f"【{category_tag.name}｜{deadline_short}】{title_clean}", 100)
        content = self._post_content(
            title=title_clean,
            assignee_id=assignee.id,
            creator_id=int(creator_id),
            deadline_ts=int(deadline_ts),
            description=description_clean,
            deliverables=deliverables_clean,
        )
        result = await forum.create_thread(
            name=thread_name,
            content=content,
            applied_tags=[category_tag, status_tags[STATUS_PENDING]],
            view=TaskActionView(self),
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            reason=reason or f"任務由 {creator_id} 建立",
        )
        thread = result.thread
        starter_message = result.message

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO club_tasks(
                    guild_id, forum_channel_id, thread_id, starter_message_id,
                    title, description, deliverables, category_tag_name,
                    assignee_id, creator_id, deadline_ts, status, created_ts,
                    reminder_mode, reminder_before_json, reminder_interval_seconds, reminder_anchor_ts,
                    unaccepted_reminder_seconds, unaccepted_reminder_sent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(guild_id), int(forum.id), int(thread.id), int(starter_message.id),
                    title_clean, description_clean, deliverables_clean, category_tag.name,
                    int(assignee.id), int(creator_id), int(deadline_ts), STATUS_PENDING, _now_ts(),
                    reminder_mode, json.dumps(reminder_before_seconds), int(reminder_interval_seconds or 0), _now_ts(),
                    int(unaccepted_reminder_seconds or 0), 0,
                ),
            )
            await db.commit()
        self.wake_task_watcher()

        try:
            await send_audited_dm(self.bot, assignee,
                "📌 你收到一項新任務\n"
                f"**{title_clean}**\n"
                f"期限：`{_fmt_dt(deadline_ts)}`\n"
                f"請前往貼文確認收到：{thread.jump_url}\n\n"
                "私訊我輸入 `!tasks` 可查看目前負責的工作。"
            )
        except Exception:
            pass

        try:
            created_task = await self._task_by_thread(int(thread.id))
            if created_task:
                try:
                    await self._sync_task_thread(created_task)
                except Exception:
                    logging.exception("failed to show default reminder on new task")
                await self._feed_task_learning(
                    task=created_task,
                    source="task_create",
                    actor_id=int(creator_id),
                    previous_task=None,
                )
        except Exception:
            logging.exception("failed to feed created task learning")
        return thread

    @task_group.command(name="create", description="開啟互動式視窗建立一般任務")
    async def create_task(self, interaction: discord.Interaction):
        if not self._is_admin(interaction):
            return await interaction.response.send_message("需要伺服器管理權限。", ephemeral=True)
        await interaction.response.send_message(
            "📌 **建立一般任務**｜先選擇負責人：",
            view=TaskCreateAssigneeView(self),
            ephemeral=True,
        )


    @task_group.command(name="workflow", description="建立多步驟流程任務")
    async def create_workflow(self, interaction: discord.Interaction):
        if not self._is_admin(interaction):
            return await interaction.response.send_message("需要伺服器管理權限。", ephemeral=True)
        workflow = self.bot.get_cog("TaskWorkflow")
        if not workflow:
            return await interaction.response.send_message("流程任務模組尚未載入。", ephemeral=True)
        await workflow.start_create(interaction)


    @task_group.command(name="edit", description="編輯目前所在的任務貼文")
    async def edit_task(self, interaction: discord.Interaction):
        if not isinstance(interaction.channel, discord.Thread):
            return await interaction.response.send_message("請在要編輯的任務論壇貼文中使用 `/task edit`。", ephemeral=True)
        task = await self._task_by_thread(interaction.channel.id)
        if not task:
            return await interaction.response.send_message("這不是由任務系統建立的貼文。", ephemeral=True)
        if interaction.user.id != task["creator_id"] and not self._is_admin(interaction):
            return await interaction.response.send_message("只有下任務的人或管理員可以編輯。", ephemeral=True)
        if not can_edit_task_status(task["status"]):
            return await interaction.response.send_message("已完成或已取消的任務不可直接編輯。", ephemeral=True)

        if (task.get("task_type") or "single") == "workflow":
            workflow = self.bot.get_cog("TaskWorkflow")
            if workflow:
                return await workflow.start_edit_outer(interaction)
            return await interaction.response.send_message("這是流程任務，請使用流程首文的「編輯流程」或「編輯可調整步驟」。", ephemeral=True)

        await interaction.response.send_message(
            f"✏️ **編輯任務**：{task['title']}\n先選擇更新後的負責人：",
            view=TaskEditAssigneeView(self, task),
            ephemeral=True,
        )

    async def _unaccepted_items(self):
        items=[]
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory=aiosqlite.Row
            c=await db.execute("SELECT task_id,title,assignee_id FROM club_tasks WHERE task_type='single' AND status=? AND accepted_ts=0 ORDER BY created_ts",(STATUS_PENDING,))
            for r in await c.fetchall():items.append({'kind':'task','id':int(r['task_id']),'title':r['title'],'assignee_id':int(r['assignee_id'])})
            try:
                c=await db.execute("SELECT s.step_id,s.step_order,s.title,s.assignee_id,t.title workflow_title FROM club_task_steps s JOIN club_tasks t ON t.task_id=s.task_id WHERE t.task_type='workflow' AND t.status NOT IN ('completed','cancelled') AND s.status='pending' AND s.accepted_ts=0 AND s.card_message_id>0 ORDER BY s.reminder_anchor_ts")
                for r in await c.fetchall():items.append({'kind':'step','id':int(r['step_id']),'step_order':int(r['step_order']),'title':f"{r['workflow_title']}｜{r['title']}",'assignee_id':int(r['assignee_id'])})
            except Exception:pass
        return items

    async def send_manual_unaccepted(self,interaction,value):
        if not self._is_admin(interaction):return await interaction.response.send_message("需要伺服器管理權限。",ephemeral=True)
        kind,sid=value.split(':',1);sid=int(sid);ok=False
        if kind=='task':
            row=await self._task_by_id(sid)
            if row and int(row.get('accepted_ts') or 0)==0 and row.get('status')==STATUS_PENDING:ok=await self._send_initial_task_dm(row)
        else:
            w=self.bot.get_cog('TaskWorkflow')
            if w:
                s=await w.step_by_id(sid)
                if s and int(s.get('accepted_ts') or 0)==0 and s.get('status')=='pending':
                    async with aiosqlite.connect(DB_PATH) as db:
                        db.row_factory=aiosqlite.Row;c=await db.execute("SELECT * FROM club_tasks WHERE task_id=?",(s['task_id'],));r=await c.fetchone()
                    if r:ok=await w.send_initial_step_dm(dict(r),s)
        await interaction.response.send_message("✅ 已重新私訊負責人。" if ok else "❌ 私訊發送失敗或工作已非待確認狀態。",ephemeral=True)

    @task_group.command(name="remind_unaccepted", description="私訊提醒尚未確認收到任務的負責人")
    async def remind_unaccepted(self,interaction:discord.Interaction):
        if not self._is_admin(interaction):return await interaction.response.send_message("需要伺服器管理權限。",ephemeral=True)
        items=await self._unaccepted_items()
        if not items:return await interaction.response.send_message("目前沒有尚未確認收到的工作。",ephemeral=True)
        await interaction.response.send_message("📬 選擇要重新私訊提醒的工作：",view=UnacceptedReminderView(self,items),ephemeral=True)

    @task_group.command(name="remind", description="人工追蹤已逾期任務，透過 Bot 私訊負責人")
    @app_commands.describe(
        task="選擇要追蹤的已逾期任務",
        message="補充提醒內容，可不填",
    )
    @app_commands.autocomplete(task=overdue_task_autocomplete)
    async def remind_overdue_task(
        self,
        interaction: discord.Interaction,
        task: str,
        message: str = "",
    ):
        try:
            task_id = int((task or "").strip())
        except ValueError:
            return await interaction.response.send_message("請從選單選擇已逾期任務。", ephemeral=True)

        task_row = await self._task_by_id(task_id)
        if not task_row:
            return await interaction.response.send_message("找不到這項任務。", ephemeral=True)
        if task_row["status"] != STATUS_OVERDUE:
            return await interaction.response.send_message("只能人工追蹤目前狀態為「已逾期」的任務。", ephemeral=True)
        if interaction.user.id != task_row["creator_id"] and not self._is_admin(interaction):
            return await interaction.response.send_message("只有下任務的人或管理員可以發送人工追蹤提醒。", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        custom_message = _clip(message, 1000)
        url = f"https://discord.com/channels/{task_row['guild_id']}/{task_row['thread_id']}"
        dm_lines = [
            "⏰ **任務人工追蹤提醒**",
            f"任務：**{task_row['title']}**",
            f"原期限：`{_fmt_dt(task_row['deadline_ts'])}`",
            "目前狀態：已逾期",
        ]
        if custom_message:
            dm_lines.extend(["", "**提醒內容**", custom_message])
        dm_lines.extend(["", f"任務連結：{url}"])
        dm_text = "\n".join(dm_lines)

        try:
            user = self.bot.get_user(int(task_row["assignee_id"])) or await self.bot.fetch_user(int(task_row["assignee_id"]))
            await send_audited_dm(self.bot, user, dm_text)
            await self._log_manual_reminder(
                task=task_row,
                sent_by=interaction.user.id,
                message=custom_message,
                success=True,
            )
            await interaction.followup.send(
                f"✅ 已透過 Bot 私訊 <@{task_row['assignee_id']}> 追蹤任務 **{task_row['title']}**。",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception as exc:
            logging.exception("manual overdue task reminder failed")
            await self._log_manual_reminder(
                task=task_row,
                sent_by=interaction.user.id,
                message=custom_message,
                success=False,
                error_message=str(exc),
            )
            await interaction.followup.send(
                "⚠️ 私訊發送失敗。可能是對方關閉了伺服器成員私訊，或 Bot 無法聯絡該使用者。",
                ephemeral=True,
            )

    @task_group.command(name="cancel", description="取消目前所在的任務貼文")
    @app_commands.describe(reason="取消原因")
    async def cancel_task(self, interaction: discord.Interaction, reason: str = "未填寫"):
        if not isinstance(interaction.channel, discord.Thread):
            return await interaction.response.send_message("請在任務論壇貼文中使用這個指令。", ephemeral=True)
        task = await self._task_by_thread(interaction.channel.id)
        if not task:
            return await interaction.response.send_message("這不是由任務系統建立的貼文。", ephemeral=True)
        if interaction.user.id != task["creator_id"] and not self._is_admin(interaction):
            return await interaction.response.send_message("只有下任務的人或管理員可以取消。", ephemeral=True)
        if task["status"] in {STATUS_COMPLETED, STATUS_CANCELLED}:
            return await interaction.response.send_message("這項任務已經結束。", ephemeral=True)

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE club_tasks SET status = ?, review_note = ? WHERE thread_id = ?",
                (STATUS_CANCELLED, _clip(reason, 800), interaction.channel.id),
            )
            await db.commit()
        await self._set_status_tag(interaction.channel, STATUS_CANCELLED)
        await self._edit_starter_view(task, None)
        if (task.get("task_type") or "single") == "workflow":
            workflow_cog = self.bot.get_cog("TaskWorkflow")
            if workflow_cog:
                try:
                    if hasattr(workflow_cog, "clear_all_views"):
                        await workflow_cog.clear_all_views(task)
                    elif hasattr(workflow_cog, "clear_control"):
                        await workflow_cog.clear_control(task)
                except Exception:
                    logging.exception("failed to clear all workflow controls after cancellation")
        await interaction.response.send_message(
            f"🛑 任務已取消。\n原因：{_clip(reason, 800)}\n<@{task['assignee_id']}>",
            allowed_mentions=discord.AllowedMentions(users=True),
        )

    async def accept_task(self, interaction: discord.Interaction):
        if not isinstance(interaction.channel, discord.Thread):
            return await interaction.response.send_message("這個按鈕只能在任務論壇貼文中使用。", ephemeral=True)
        task = await self._task_by_thread(interaction.channel.id)
        if not task:
            return await interaction.response.send_message("找不到任務資料。", ephemeral=True)
        if interaction.user.id != task["assignee_id"]:
            return await interaction.response.send_message("只有這項任務的負責人可以確認收到。", ephemeral=True)
        if task["status"] != STATUS_PENDING:
            return await interaction.response.send_message("這項任務目前不需要再次確認。", ephemeral=True)

        accepted_ts = _now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE club_tasks SET status = ?, accepted_ts = ?, reminder_anchor_ts = ?, reminder_last_sent_ts = 0 WHERE thread_id = ?",
                (STATUS_IN_PROGRESS, accepted_ts, accepted_ts, interaction.channel.id),
            )
            await db.execute("DELETE FROM task_reminder_events WHERE task_id=?", (int(task["task_id"]),))
            await db.commit()
        self.wake_task_watcher()
        await self._set_status_tag(interaction.channel, STATUS_IN_PROGRESS)
        await interaction.response.send_message(f"✅ {interaction.user.mention} 已確認收到任務。")
        try:
            await self._edit_starter_view(task, TaskSubmitOnlyView(self))
        except Exception:
            logging.exception("failed to remove accept button after task acceptance")

    async def submit_task(self, interaction: discord.Interaction):
        if not isinstance(interaction.channel, discord.Thread):
            return await interaction.response.send_message("這個按鈕只能在任務論壇貼文中使用。", ephemeral=True)
        task = await self._task_by_thread(interaction.channel.id)
        if not task:
            return await interaction.response.send_message("找不到任務資料。", ephemeral=True)
        if interaction.user.id != task["assignee_id"]:
            return await interaction.response.send_message("只有這項任務的負責人可以提交完成。", ephemeral=True)
        if task["status"] not in {STATUS_IN_PROGRESS, STATUS_REJECTED, STATUS_OVERDUE}:
            return await interaction.response.send_message("這項任務目前不能提交驗收。", ephemeral=True)

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE club_tasks SET status = ?, submitted_ts = ?, review_note = '' WHERE thread_id = ?",
                (STATUS_PENDING_REVIEW, _now_ts(), interaction.channel.id),
            )
            await db.commit()
        await self._set_status_tag(interaction.channel, STATUS_PENDING_REVIEW)
        await self._edit_starter_view(task, None)
        await interaction.response.send_message(
            "📤 **任務已提交驗收**\n"
            f"<@{task['creator_id']}>，{interaction.user.mention} 已提交 **{task['title']}**。\n"
            "請確認貼文中的成果後選擇驗收完成或退回修改。",
            view=TaskReviewView(self),
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )

    async def approve_task(self, interaction: discord.Interaction):
        if not isinstance(interaction.channel, discord.Thread):
            return await interaction.response.send_message("這個按鈕只能在任務論壇貼文中使用。", ephemeral=True)
        task = await self._task_by_thread(interaction.channel.id)
        if not task:
            return await interaction.response.send_message("找不到任務資料。", ephemeral=True)
        policy = policy_for(self.bot)
        if not can_review(policy, interaction.user, task["creator_id"]):
            return await interaction.response.send_message(f"依目前驗收規則，只有{review_description(policy)}可以驗收。", ephemeral=True)
        if task["status"] != STATUS_PENDING_REVIEW:
            return await interaction.response.send_message("這項任務目前不是待驗收狀態。", ephemeral=True)

        now = _now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                UPDATE club_tasks
                SET status = ?, completed_ts = ?, reviewed_by = ?, review_note = ''
                WHERE thread_id = ?
                """,
                (STATUS_COMPLETED, now, interaction.user.id, interaction.channel.id),
            )
            await db.commit()
        await self._set_status_tag(interaction.channel, STATUS_COMPLETED)
        await self._edit_starter_view(task, None)
        try:
            await interaction.message.edit(view=None)
        except Exception:
            logging.exception("failed to clear review buttons after approval")
        await interaction.response.send_message(
            "✅ **任務驗收完成**\n"
            f"完成者：<@{task['assignee_id']}>\n"
            f"驗收者：{interaction.user.mention}\n"
            f"完成時間：`{_fmt_dt(now)}`\n"
            f"本貼文將於 {_archive_delay_hours()} 小時後自動封存。",
            allowed_mentions=discord.AllowedMentions(users=True),
        )
        try:
            user = self.bot.get_user(int(task["assignee_id"])) or await self.bot.fetch_user(int(task["assignee_id"]))
            await send_audited_dm(self.bot, user, f"✅ 任務 **{task['title']}** 已由 {interaction.user.display_name} 驗收完成。\n{interaction.channel.jump_url}")
        except Exception:
            pass

    async def reject_task(self, interaction: discord.Interaction, thread_id: int, reason: str):
        task = await self._task_by_thread(thread_id)
        if not task:
            return await interaction.response.send_message("找不到任務資料。", ephemeral=True)
        policy = policy_for(self.bot)
        if not can_review(policy, interaction.user, task["creator_id"]):
            return await interaction.response.send_message(f"依目前驗收規則，只有{review_description(policy)}可以退回。", ephemeral=True)
        if task["status"] != STATUS_PENDING_REVIEW:
            return await interaction.response.send_message("這項任務目前不是待驗收狀態。", ephemeral=True)

        thread = interaction.channel
        if not isinstance(thread, discord.Thread):
            thread = self.bot.get_channel(int(thread_id))
        if not isinstance(thread, discord.Thread):
            return await interaction.response.send_message("找不到任務貼文。", ephemeral=True)

        reason_clean = _clip(reason, 800)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE club_tasks SET status = ?, reviewed_by = ?, review_note = ? WHERE thread_id = ?",
                (STATUS_REJECTED, interaction.user.id, reason_clean, thread_id),
            )
            await db.commit()
        await self._set_status_tag(thread, STATUS_IN_PROGRESS)
        await self._edit_starter_view(task, TaskSubmitOnlyView(self))
        try:
            await interaction.message.edit(view=None)
        except Exception:
            logging.exception("failed to clear review buttons after rejection")
        await interaction.response.send_message(
            "↩️ **任務已退回修改**\n"
            f"<@{task['assignee_id']}>\n"
            f"退回原因：{reason_clean}\n"
            "完成修改後，請再次按「提交完成」。",
            allowed_mentions=discord.AllowedMentions(users=True),
        )
        try:
            await self._edit_starter_view(task, TaskSubmitOnlyView(self))
        except Exception:
            logging.exception("failed to restore submit button after rejection")
        try:
            user = self.bot.get_user(int(task["assignee_id"])) or await self.bot.fetch_user(int(task["assignee_id"]))
            await send_audited_dm(self.bot, user,
                f"↩️ 任務 **{task['title']}** 已退回修改。\n"
                f"原因：{reason_clean}\n{thread.jump_url}"
            )
        except Exception:
            pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.guild is not None:
            return
        raw_content = (message.content or "").strip()
        lowered = raw_content.lower()
        if lowered not in {"!tasks", "!task"}:
            return

        response_text = ""
        success = False
        error_message = ""
        try:
            rows = await self._active_tasks_for_user(message.author.id)
            if not rows:
                response_text = "✅ 你目前沒有尚未完成的工作。"
            else:
                status_text = {
                    STATUS_PENDING: "待確認",
                    STATUS_IN_PROGRESS: "進行中",
                    STATUS_PENDING_REVIEW: "待驗收",
                    STATUS_REJECTED: "已退回修改",
                    STATUS_OVERDUE: "已逾期",
                    "waiting": "待啟動",
                }
                lines = ["📋 **你目前負責的工作**"]
                for row in rows:
                    url = f"https://discord.com/channels/{row['guild_id']}/{row['thread_id']}"
                    lines.append(
                        f"\n**{row['title']}**\n"
                        f"分類：{row['category_tag_name'] or '未分類'}\n"
                        f"狀態：{status_text.get(row['status'], row['status'])}\n"
                        f"期限：`{_fmt_dt(row['deadline_ts'])}`\n"
                        f"[前往任務貼文]({url})"
                    )
                lines.append(f"\n目前共有 **{len(rows)}** 件未完成工作。")
                response_text = "\n".join(lines)[:1950]
            await send_audited_dm(self.bot, message.author, response_text, source="dm:!tasks")
            success = True
        except Exception as exc:
            logging.exception("task DM command failed")
            error_message = str(exc)
            response_text = "任務查詢時發生錯誤，已記錄給管理員查看。"
            try:
                await send_audited_dm(self.bot, message.author, response_text, source="dm:!tasks:error")
            except Exception:
                pass
        finally:
            await self._log_dm_command(
                user_id=message.author.id,
                command_name="tasks",
                raw_content=raw_content,
                response_text=response_text,
                success=success,
                error_message=error_message,
            )
            await report_incoming_dm(
                self.bot,
                user_id=message.author.id,
                content=raw_content,
                source="dm:!tasks",
                response=response_text,
                success=success,
                error_message=error_message,
            )


    async def _mark_task_thread_deleted(self, task: dict, *, reason: str = "任務論壇貼文已手動刪除"):
        """Discord 論壇任務貼文被手動刪除後，停止所有提醒與追蹤，但保留稽核紀錄。"""
        if not task:
            return
        if task.get("status") in {STATUS_COMPLETED, STATUS_CANCELLED} and int(task.get("deleted_ts") or 0):
            return
        now = _now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                UPDATE club_tasks
                SET status=?, review_note=?, reminder_sent=1, overdue_notified=1,
                    archived_ts=CASE WHEN archived_ts=0 THEN ? ELSE archived_ts END,
                    deleted_ts=?
                WHERE task_id=?
                """,
                (
                    STATUS_CANCELLED,
                    _clip(reason, 500),
                    now,
                    now,
                    int(task["task_id"]),
                ),
            )
            await db.commit()
        logging.info("task %s marked cancelled because thread was deleted", task.get("task_id"))

    async def _ensure_task_thread_exists(self, task: dict) -> bool:
        """提醒/逾期處理前再次確認任務貼文仍存在。404 才視為手動刪除；權限錯誤不誤判。"""
        thread_id = int(task.get("thread_id") or 0)
        if not thread_id:
            await self._mark_task_thread_deleted(task, reason="任務缺少論壇貼文 ID")
            return False
        cached = self.bot.get_channel(thread_id)
        if isinstance(cached, discord.Thread):
            return True
        try:
            fetched = await self.bot.fetch_channel(thread_id)
            return isinstance(fetched, discord.Thread)
        except discord.NotFound:
            await self._mark_task_thread_deleted(task)
            return False
        except discord.Forbidden:
            logging.warning("cannot verify task thread %s due to permission", thread_id)
            return True
        except Exception:
            logging.exception("failed to verify task thread %s", thread_id)
            return True

    @commands.Cog.listener("on_raw_thread_delete")
    async def on_raw_thread_delete_task_cleanup(self, payload):
        """論壇貼文被手動刪除時，立即停止這項任務的 Bot 追蹤。"""
        try:
            thread_id = int(getattr(payload, "thread_id", 0) or 0)
            if not thread_id:
                return
            task = await self._task_by_thread(thread_id)
            if task:
                await self._mark_task_thread_deleted(task)
        except Exception:
            logging.exception("failed to handle raw thread delete for task cleanup")

    @tasks.loop(hours=6)
    async def task_watcher(self):
        now=_now_ts(); active=(STATUS_PENDING,STATUS_IN_PROGRESS,STATUS_REJECTED,STATUS_OVERDUE)
        ph=",".join("?" for _ in active)
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory=aiosqlite.Row
            cur=await db.execute(f"SELECT * FROM club_tasks WHERE status IN ({ph}) ORDER BY deadline_ts ASC LIMIT 100",active)
            rows=[dict(r) for r in await cur.fetchall()]
            archive_before=now-_archive_delay_hours()*3600
            cur=await db.execute("SELECT * FROM club_tasks WHERE status=? AND completed_ts>0 AND completed_ts<=? AND archived_ts=0 LIMIT 20",(STATUS_COMPLETED,archive_before))
            archive_rows=[dict(r) for r in await cur.fetchall()]
        for row in rows:
            if not await self._ensure_task_thread_exists(row): continue

            # 指派後仍未確認收到：只重送一次與初次相同的 DM。
            ua=int(row.get("unaccepted_reminder_seconds") or 0);sent=int(row.get("unaccepted_reminder_sent") or 0)
            if row.get("status")==STATUS_PENDING and int(row.get("accepted_ts") or 0)==0 and ua>0 and not sent and now>=int(row.get("created_ts") or now)+ua:
                if await self._send_initial_task_dm(row):
                    async with aiosqlite.connect(DB_PATH) as db:
                        await db.execute("UPDATE club_tasks SET unaccepted_reminder_sent=1 WHERE task_id=?",(row["task_id"],));await db.commit()

            # 一般任務逾期後每天 DM 一次。第一次逾期仍由下方既有 overdue handling
            # 負責改標籤、公開 Thread 訊息與首次 DM；從逾期第 2 天起固定每日提醒。
            if int(row.get("deadline_ts") or 0) <= now and int(row.get("overdue_notified") or 0):
                day=max(1,((now-int(row["deadline_ts"]))//86400)+1)
                key=f"overdue:{day}"
                async with aiosqlite.connect(DB_PATH) as db:
                    cur=await db.execute("SELECT 1 FROM task_reminder_events WHERE task_id=? AND reminder_key=?",(row["task_id"],key))
                    already=await cur.fetchone()
                if not already:
                    try:
                        thread=await self._task_thread(row)
                        user=self.bot.get_user(int(row["assignee_id"])) or await self.bot.fetch_user(int(row["assignee_id"]))
                        await send_audited_dm(self.bot, user,
                            f"⚠️ 任務仍逾期｜**{row['title']}**\n"
                            f"原期限：`{_fmt_dt(row['deadline_ts'])}`\n"
                            f"目前仍未完成，請儘速處理。\n{thread.jump_url}"
                        )
                        async with aiosqlite.connect(DB_PATH) as db:
                            await db.execute(
                                "INSERT OR IGNORE INTO task_reminder_events(task_id,reminder_key,scheduled_ts,sent_ts,success) VALUES(?,?,?,?,1)",
                                (row["task_id"],key,now,now),
                            )
                            await db.commit()
                    except Exception:
                        logging.exception("daily overdue reminder failed: %s",row.get("task_id"))

            mode=(row.get("reminder_mode") or "deadline").lower()
            due=[]
            if mode=="deadline" and row["deadline_ts"]>now:
                try: vals=[int(x) for x in json.loads(row.get("reminder_before_json") or "[86400]")]
                except Exception: vals=[86400]
                for sec in vals:
                    scheduled=int(row["deadline_ts"])-sec
                    if scheduled<=now:
                        key=f"deadline:{sec}"
                        async with aiosqlite.connect(DB_PATH) as db:
                            cur=await db.execute("SELECT 1 FROM task_reminder_events WHERE task_id=? AND reminder_key=?",(row["task_id"],key))
                            if not await cur.fetchone(): due.append((key,scheduled,f"截止前 {_human_reminder(sec)}"))
            elif mode=="recurring":
                interval=int(row.get("reminder_interval_seconds") or 0); base=reminder_reference_ts(row)
                if interval>=3600 and now>=base+interval:
                    scheduled=base+((now-base)//interval)*interval
                    due.append((f"recurring:{scheduled}",scheduled,f"每 {_human_reminder(interval)} 定期確認"))
            for key,scheduled,label in due:
                try:
                    user=self.bot.get_user(int(row["assignee_id"])) or await self.bot.fetch_user(int(row["assignee_id"]))
                    url=f"https://discord.com/channels/{row['guild_id']}/{row['thread_id']}"
                    await send_audited_dm(self.bot, user, f"⏰ **任務提醒**\n{row['title']}\n提醒：{label}\n期限：`{_fmt_dt(row['deadline_ts'])}`\n{url}\n\n私訊我輸入 `!tasks` 可查看全部未完成工作。")
                    async with aiosqlite.connect(DB_PATH) as db:
                        await db.execute("INSERT OR IGNORE INTO task_reminder_events(task_id,reminder_key,scheduled_ts,sent_ts,success) VALUES(?,?,?,?,1)",(row["task_id"],key,scheduled,now))
                        if mode=="recurring": await db.execute("UPDATE club_tasks SET reminder_last_sent_ts=? WHERE task_id=?",(now,row["task_id"]))
                        await db.commit()
                except Exception as exc:
                    logging.exception("task reminder DM failed: %s",row.get("task_id"))
            if row["deadline_ts"]<=now and not int(row.get("overdue_notified") or 0):
                try:
                    thread=await self._task_thread(row); await self._set_status_tag(thread,STATUS_OVERDUE)
                    await thread.send(f"⚠️ <@{row['assignee_id']}> 任務已超過截止時間 `{_fmt_dt(row['deadline_ts'])}`。",allowed_mentions=discord.AllowedMentions(users=True))
                    user=self.bot.get_user(int(row["assignee_id"])) or await self.bot.fetch_user(int(row["assignee_id"]))
                    await send_audited_dm(self.bot, user, f"⚠️ 任務 **{row['title']}** 已逾期。\n原期限：`{_fmt_dt(row['deadline_ts'])}`\n{thread.jump_url}")
                    async with aiosqlite.connect(DB_PATH) as db:
                        await db.execute("UPDATE club_tasks SET status=?, overdue_notified=1 WHERE task_id=?",(STATUS_OVERDUE,row["task_id"]))
                        day=max(1,((now-int(row["deadline_ts"]))//86400)+1)
                        await db.execute(
                            "INSERT OR IGNORE INTO task_reminder_events(task_id,reminder_key,scheduled_ts,sent_ts,success) VALUES(?,?,?,?,1)",
                            (row["task_id"],f"overdue:{day}",now,now),
                        )
                        await db.commit()
                except Exception: logging.exception("task overdue handling failed: %s",row.get("task_id"))
        for row in archive_rows:
            try:
                if not await self._ensure_task_thread_exists(row): continue
                thread=await self._task_thread(row)

                # 正式封存前，清除首文與 Thread 內 Bot 留下的所有操作按鈕。
                # 避免日後手動解除封存時，舊的確認／提交／驗收／退回按鈕重新可操作。
                try:
                    starter=await thread.fetch_message(int(row["starter_message_id"]))
                    await starter.edit(view=None)
                except Exception:
                    pass
                try:
                    async for msg in thread.history(limit=100):
                        if self.bot.user and msg.author.id == self.bot.user.id and getattr(msg, "components", None):
                            try:
                                await msg.edit(view=None)
                            except Exception:
                                pass
                except Exception:
                    logging.exception("failed clearing task buttons before archive: %s",row.get("task_id"))

                if not thread.archived: await thread.edit(archived=True,reason="任務完成後自動封存")
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute("UPDATE club_tasks SET archived_ts=? WHERE task_id=?",(now,row["task_id"])); await db.commit()
            except Exception: logging.exception("task archive failed: %s",row.get("task_id"))

    @task_watcher.before_loop
    async def before_task_watcher(self):
        await self.bot.wait_until_ready()
        await self._init_tables()


async def setup(bot: commands.Bot):
    await bot.add_cog(Task(bot))
