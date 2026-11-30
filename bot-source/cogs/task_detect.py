# Submission source-review copy; upstream production files were not edited.
import asyncio
import json
import logging
import os
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

import aiohttp
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands, tasks

DB_PATH = os.getenv("DB_PATH", "data/bot.db")
TW_TZ = timezone(timedelta(hours=8))
TASK_DETECT_VERSION = "2026-10-04-v21-filters-sensitivity"
OPEN_TOPIC_DEFAULT_HOURS = 48
# 明確停用任務偵測的頻道；另可用 TASK_DETECT_EXCLUDED_CHANNEL_IDS 擴充。
DEFAULT_TASK_DETECT_EXCLUDED_CHANNEL_IDS: set[int] = set()
DEFAULT_TASK_DETECT_THRESHOLD = 70
DEFAULT_TASK_DETECT_AI_PREFILTER_THRESHOLD = 30

# v7 adaptive smart-gate signals. These are broad semantic categories, not a fixed task vocabulary.
ADAPTIVE_FUTURE_RE = re.compile(r"(?:今天|明天|後天|今晚|明早|下週|下周|下禮拜|這週|這周|本週|本周|禮拜[一二三四五六日天]|星期[一二三四五六日天]|週[一二三四五六日天]|\d{1,2}[/:月]\d{1,2}|\d{1,2}[:：]\d{2}|之前|以前|前完成|截止|期限)")
ADAPTIVE_ACTION_RE = re.compile(r"(?:要做|要弄|要處理|要整理|要完成|完成|做個|做一下|弄一下|處理|整理|記錄|紀錄|統整|準備|修改|改一下|製作|聯絡|確認|補上|丟上來|上傳|提交|寫|排|安排|追蹤|彙整)")
ADAPTIVE_ASSIGN_RE = re.compile(r"(?:麻煩|請|交給|負責|幫忙|可以做嗎|能不能|你可以|你來|我來|我會|我再|我下週|我下禮拜|之後我)")
ADAPTIVE_COMPLETE_RE = re.compile(r"(?:完成|做好|弄好|處理完|整理完|交付|提交|回報|驗收)")

CANDIDATE_WATCHING = "watching"
CANDIDATE_NOTIFIED = "notified"
CANDIDATE_CREATED = "created"
CANDIDATE_IGNORED = "ignored"
CANDIDATE_DUPLICATE = "duplicate"
CANDIDATE_CANCELLED = "cancelled"

TASK_WORDS = (
    "負責", "處理", "製作", "修改", "整理", "準備", "更新", "聯絡", "詢問", "確認",
    "上傳", "完成", "提供", "追蹤", "報名", "申請", "購買", "設計", "撰寫", "寄", "通知",
    "安排", "統整", "回覆", "找", "做", "處理一下", "幫忙", "丟上來", "傳上來",
    "補上", "補一下", "改一下", "彩排", "跑班", "文案", "宣傳單",
)
DECISION_WORDS = (
    "確定", "定案", "就這樣", "照這個", "照這版", "就照", "沒問題", "好那", "那就",
    "決定", "確定要", "可以就這樣", "ok", "okay",
)
COMMIT_WORDS = ("我來", "我處理", "我負責", "可以", "好", "收到", "沒問題", "ok", "okay", "行")
HOLD_WORDS = (
    "先不要", "等等", "等一下", "暫緩", "擱置", "先擱", "再討論", "之後再說", "不確定",
    "先別", "先放著", "取消", "不用了", "改天", "先不做", "還沒確定",
)
QUESTION_FOLLOWUP_WORDS = ("做到哪", "進度", "好了嗎", "完成了嗎", "目前", "改一下", "補一下", "再修", "追一下")

# AI 前置篩選不是最終任務判斷，只用來避免把純聊天全部送到 Groq。
# 這些只是輕量提示；即使沒有命中特定詞，只要有 @人、期限、Reaction、回覆關係、多人承接等結構訊號仍可進 AI。
PREFILTER_DIRECTIVE_RE = re.compile(r"(?:你|妳|麻煩|幫我|幫忙|記得|順便|再|先).{0,18}(?:一下|一下嗎|處理|弄|改|補|傳|丟|問|聯絡|確認|整理|準備|完成)")
PREFILTER_DATE_RE = re.compile(r"(?:今天|明天|後天|週|周|星期|禮拜|\d{1,2}[/-]\d{1,2}|\d{1,2}[:：]\d{2}|上午|下午|晚上|中午)")

POSITIVE_EMOJI = {"✅", "☑️", "👍", "👌", "🆗", "💯", "🙆", "🫡"}
NEGATIVE_EMOJI = {"❌", "👎", "🙅", "🚫"}
HOLD_EMOJI = {"🤔", "⏸️", "👀"}


def _now_ts() -> int:
    return int(time.time())


def _fmt_dt(ts: int | None) -> str:
    if not ts:
        return "未設定"
    return datetime.fromtimestamp(int(ts), TW_TZ).strftime("%Y-%m-%d %H:%M")


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _env_int(name: str, default: int) -> int:
    try:
        return int((os.getenv(name) or str(default)).strip())
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    value = (os.getenv(name) or ("true" if default else "false")).strip().casefold()
    return value not in {"0", "false", "no", "off", ""}


def _id_set_from_env(name: str) -> set[int]:
    values = set()
    for part in (os.getenv(name) or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            values.add(int(part))
        except ValueError:
            continue
    return values


def _is_excluded_task_detect_channel(message: discord.Message) -> bool:
    channel_id = int(getattr(getattr(message, "channel", None), "id", 0) or 0)
    return _is_excluded_task_detect_channel_id(channel_id)


def _is_excluded_task_detect_channel_id(channel_id: int) -> bool:
    configured = _id_set_from_env("TASK_DETECT_EXCLUDED_CHANNEL_IDS")
    channel_id = int(channel_id or 0)
    return channel_id in DEFAULT_TASK_DETECT_EXCLUDED_CHANNEL_IDS or channel_id in configured


def _message_targets_bot(message: discord.Message) -> bool:
    return any(bool(getattr(member, "bot", False)) for member in (getattr(message, "mentions", None) or []))


def _normalize(text: str) -> str:
    text = (text or "").casefold()
    text = re.sub(r"<@!?\d+>", " ", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)
    return text


def _ngrams(text: str, n: int = 2) -> set[str]:
    text = _normalize(text)
    if not text:
        return set()
    if len(text) <= n:
        return {text}
    return {text[i : i + n] for i in range(len(text) - n + 1)}


def _similarity(a: str, b: str) -> float:
    na, nb = _normalize(a), _normalize(b)
    if not na or not nb:
        return 0.0
    seq = SequenceMatcher(None, na, nb).ratio()
    ga, gb = _ngrams(na), _ngrams(nb)
    jac = len(ga & gb) / max(1, len(ga | gb))
    return max(seq, jac)


def _contains_any(text: str, words) -> bool:
    low = (text or "").casefold()
    return any(word.casefold() in low for word in words)


def _emoji_semantic(emoji: discord.PartialEmoji | str) -> str:
    value = str(emoji)
    if value in POSITIVE_EMOJI:
        return "positive"
    if value in NEGATIVE_EMOJI:
        return "negative"
    if value in HOLD_EMOJI:
        return "hold"
    name = getattr(emoji, "name", None) or value
    low = str(name).casefold()
    if any(k in low for k in ("ok", "yes", "good", "agree", "收到", "確認", "同意", "好", "讚", "敬禮", "可以")):
        return "positive"
    if any(k in low for k in ("no", "bad", "拒", "否", "不要", "不行", "叉")):
        return "negative"
    if any(k in low for k in ("think", "wait", "question", "想", "等等", "疑", "問", "暫")):
        return "hold"
    return "neutral"


def _parse_clock(text: str) -> tuple[int, int] | None:
    m = re.search(r"(?:(上午|早上|下午|晚上|中午)\s*)?(\d{1,2})(?:[:：點時](\d{1,2})?)?", text)
    if not m:
        return None
    period, h, minute = m.group(1), int(m.group(2)), m.group(3)
    minute = int(minute or 0)
    if period in {"下午", "晚上"} and h < 12:
        h += 12
    if period == "中午" and h < 11:
        h += 12
    if 0 <= h <= 23 and 0 <= minute <= 59:
        return h, minute
    return None


def _parse_deadline(text: str, now: datetime | None = None) -> tuple[int, str] | tuple[None, str]:
    now = now or datetime.now(TW_TZ)
    text = text or ""
    clock = _parse_clock(text)
    hour, minute = clock if clock else (23, 59)

    m = re.search(r"(?:(20\d{2})[/-])?(\d{1,2})[/-](\d{1,2})", text)
    if m:
        year = int(m.group(1) or now.year)
        month, day = int(m.group(2)), int(m.group(3))
        try:
            dt = datetime(year, month, day, hour, minute, tzinfo=TW_TZ)
            if dt <= now and m.group(1) is None:
                dt = dt.replace(year=year + 1)
            return int(dt.timestamp()), "explicit"
        except ValueError:
            pass

    if "後天" in text:
        dt = (now + timedelta(days=2)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return int(dt.timestamp()), "relative"
    if "明天" in text or "明日" in text:
        dt = (now + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return int(dt.timestamp()), "relative"
    if "今天" in text or "今日" in text:
        dt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if dt > now:
            return int(dt.timestamp()), "relative"

    weekday_map = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
    wm = re.search(r"(下週|下周|本週|本周|這週|这周|下星期|本星期|這星期|星期|下禮拜|本禮拜|這禮拜|禮拜|週|周)([一二三四五六日天])", text)
    if wm:
        prefix, wd = wm.group(1), weekday_map[wm.group(2)]
        delta = (wd - now.weekday()) % 7
        if prefix in {"下週", "下周", "下星期", "下禮拜"}:
            delta = delta + 7 if delta <= 6 else delta
        elif delta == 0:
            delta = 0 if now.replace(hour=hour, minute=minute, second=0, microsecond=0) > now else 7
        dt = (now + timedelta(days=delta)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return int(dt.timestamp()), "relative"

    if any(k in text for k in ("這週內", "本週內", "這周內", "本周內", "這週", "本週")):
        delta = 6 - now.weekday()
        dt = (now + timedelta(days=delta)).replace(hour=23, minute=59, second=0, microsecond=0)
        return int(dt.timestamp()), "inferred"
    if any(k in text for k in ("下週內", "下周內", "下週", "下周")):
        delta = 13 - now.weekday()
        dt = (now + timedelta(days=delta)).replace(hour=23, minute=59, second=0, microsecond=0)
        return int(dt.timestamp()), "inferred"
    return None, "missing"


def _extract_user_id(value: str) -> int | None:
    m = re.search(r"\d{15,22}", value or "")
    return int(m.group(0)) if m else None



class CandidateEditModal(discord.ui.Modal):
    def __init__(self, cog: "TaskDetect", candidate: dict, assignee_id: int, category: str):
        super().__init__(title="補充／修改候選任務")
        self.cog = cog
        self.candidate_id = int(candidate["candidate_id"])
        self.assignee_id = int(assignee_id or 0)
        self.category = (category or "").strip()
        self.title_input = discord.ui.TextInput(
            label="任務名稱",
            default=_clip(candidate.get("title", ""), 100),
            max_length=100,
        )
        self.deadline_input = discord.ui.TextInput(
            label="截止時間",
            placeholder="2026-09-03 23:59",
            default=_fmt_dt(candidate.get("deadline_ts")) if candidate.get("deadline_ts") else "",
            max_length=32,
        )
        self.description_input = discord.ui.TextInput(
            label="工作內容",
            style=discord.TextStyle.paragraph,
            default=_clip(candidate.get("description", ""), 900),
            max_length=1000,
        )
        for item in (self.title_input, self.deadline_input, self.description_input):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.finish_candidate_from_modal(
            interaction,
            self.candidate_id,
            title=str(self.title_input.value),
            assignee_id=self.assignee_id,
            deadline_text=str(self.deadline_input.value),
            category=self.category,
            description=str(self.description_input.value),
        )


class CandidateCategorySelect(discord.ui.Select):
    def __init__(self, cog: "TaskDetect", candidate: dict, assignee_id: int, options: list[discord.SelectOption]):
        super().__init__(
            placeholder="選擇任務論壇既有分類標籤",
            min_values=1,
            max_values=1,
            options=options[:25],
        )
        self.cog = cog
        self.candidate = candidate
        self.assignee_id = int(assignee_id)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(
            CandidateEditModal(
                self.cog,
                self.candidate,
                self.assignee_id,
                self.values[0],
            )
        )


class CandidateCategorySetupView(discord.ui.View):
    def __init__(self, cog: "TaskDetect", candidate: dict, assignee_id: int, options: list[discord.SelectOption]):
        super().__init__(timeout=180)
        self.add_item(CandidateCategorySelect(cog, candidate, assignee_id, options))


class CandidateAssigneeSelect(discord.ui.UserSelect):
    def __init__(self, cog: "TaskDetect", candidate: dict):
        super().__init__(placeholder="選擇正式負責人", min_values=1, max_values=1)
        self.cog = cog
        self.candidate = candidate

    async def callback(self, interaction: discord.Interaction):
        selected = self.values[0]
        options = await self.cog._category_select_options(int(self.candidate["guild_id"]))
        if not options:
            return await interaction.response.send_message(
                "任務論壇目前沒有可用的分類標籤，請先到論壇設定新增分類。",
                ephemeral=True,
            )
        await interaction.response.send_message(
            "接著請選擇正式任務分類：",
            view=CandidateCategorySetupView(self.cog, self.candidate, int(selected.id), options),
            ephemeral=True,
        )


class CandidateEditSetupView(discord.ui.View):
    def __init__(self, cog: "TaskDetect", candidate: dict):
        super().__init__(timeout=180)
        self.add_item(CandidateAssigneeSelect(cog, candidate))



class ExistingTaskUpdateModal(discord.ui.Modal, title="更新既有任務"):
    def __init__(self, cog: "TaskDetect", candidate: dict, task: dict, assignee_id: int, category: str):
        super().__init__()
        self.cog = cog
        self.candidate = candidate
        self.task = task
        self.assignee_id = int(assignee_id)
        self.category = category
        self.title_input = discord.ui.TextInput(label="任務名稱", default=_clip(candidate.get("title") or task.get("title") or "", 100), max_length=100)
        self.deadline_input = discord.ui.TextInput(label="截止時間", default=_fmt_dt(candidate.get("deadline_ts") or task.get("deadline_ts")), placeholder="2026-09-14 23:59", max_length=32)
        self.description_input = discord.ui.TextInput(label="工作內容", style=discord.TextStyle.paragraph, default=_clip(candidate.get("description") or task.get("description") or "", 900), max_length=1000)
        self.deliverables_input = discord.ui.TextInput(label="交付項目（可留空）", style=discord.TextStyle.paragraph, required=False, default=_clip(candidate.get("deliverables") or task.get("deliverables") or "", 500), max_length=600)
        for item in (self.title_input, self.deadline_input, self.description_input, self.deliverables_input):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.apply_candidate_to_existing(
            interaction,
            candidate_id=int(self.candidate["candidate_id"]),
            task_id=int(self.task["task_id"]),
            title=str(self.title_input.value),
            assignee_id=self.assignee_id,
            category=self.category,
            deadline_text=str(self.deadline_input.value),
            description=str(self.description_input.value),
            deliverables=str(self.deliverables_input.value or ""),
        )


class ExistingTaskCategorySelect(discord.ui.Select):
    def __init__(self, cog: "TaskDetect", candidate: dict, task: dict, assignee_id: int, options: list[discord.SelectOption]):
        super().__init__(placeholder=f"目前分類：{task.get('category_tag_name') or '未分類'}", min_values=1, max_values=1, options=options[:25])
        self.cog = cog
        self.candidate = candidate
        self.task = task
        self.assignee_id = int(assignee_id)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(ExistingTaskUpdateModal(self.cog, self.candidate, self.task, self.assignee_id, self.values[0]))


class ExistingTaskCategoryView(discord.ui.View):
    def __init__(self, cog: "TaskDetect", candidate: dict, task: dict, assignee_id: int, options: list[discord.SelectOption]):
        super().__init__(timeout=180)
        self.add_item(ExistingTaskCategorySelect(cog, candidate, task, assignee_id, options))


class ExistingTaskAssigneeSelect(discord.ui.UserSelect):
    def __init__(self, cog: "TaskDetect", candidate: dict, task: dict):
        super().__init__(placeholder="選擇更新後的正式負責人", min_values=1, max_values=1)
        self.cog = cog
        self.candidate = candidate
        self.task = task

    async def callback(self, interaction: discord.Interaction):
        options = await self.cog._category_select_options(int(self.candidate["guild_id"]))
        if not options:
            return await interaction.response.send_message("任務論壇目前沒有可用的分類標籤。", ephemeral=True)
        await interaction.response.send_message(
            "接著選擇更新後的任務分類：",
            view=ExistingTaskCategoryView(self.cog, self.candidate, self.task, int(self.values[0].id), options),
            ephemeral=True,
        )


class ExistingTaskAssigneeView(discord.ui.View):
    def __init__(self, cog: "TaskDetect", candidate: dict, task: dict):
        super().__init__(timeout=180)
        self.add_item(ExistingTaskAssigneeSelect(cog, candidate, task))



class ManualExistingTaskSelect(discord.ui.Select):
    def __init__(self, cog: "TaskDetect", candidate: dict, options: list[discord.SelectOption]):
        super().__init__(
            placeholder="請選擇既有任務",
            min_values=1,
            max_values=1,
            options=options[:25],
        )
        self.cog = cog
        self.candidate = candidate

    async def callback(self, interaction: discord.Interaction):
        task_id = int(self.values[0])
        task_cog = self.cog.bot.get_cog("Task")
        if not task_cog:
            return await interaction.response.send_message("Task 模組尚未載入。", ephemeral=True)
        task = await task_cog._task_by_id(task_id)
        if not task:
            return await interaction.response.send_message("找不到選定的既有任務。", ephemeral=True)
        await interaction.response.send_message(
            f"🔗 **選定既有任務**：{task['title']}\n"
            "請選擇只歸入追蹤，或同步修改正式任務資料。",
            view=ExistingTaskChoiceView(self.cog, self.candidate, task),
            ephemeral=True,
        )


class ManualExistingTaskSelectView(discord.ui.View):
    def __init__(self, cog: "TaskDetect", candidate: dict, options: list[discord.SelectOption]):
        super().__init__(timeout=180)
        self.add_item(ManualExistingTaskSelect(cog, candidate, options))


class ExistingTaskChoiceView(discord.ui.View):
    def __init__(self, cog: "TaskDetect", candidate: dict, task: dict):
        super().__init__(timeout=180)
        self.cog = cog
        self.candidate = candidate
        self.task = task

    @discord.ui.button(label="僅歸入追蹤", style=discord.ButtonStyle.secondary, emoji="🔗")
    async def track_only(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.finalize_relate_without_update(interaction, int(self.candidate["candidate_id"]), int(self.task["task_id"]))

    @discord.ui.button(label="更新既有任務", style=discord.ButtonStyle.primary, emoji="✏️")
    async def update_existing(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message(
            f"✏️ **更新既有任務**：{self.task.get('title') or '未命名任務'}\n先選擇更新後的負責人：",
            view=ExistingTaskAssigneeView(self.cog, self.candidate, self.task),
            ephemeral=True,
        )



class CandidateCorrectionModal(discord.ui.Modal, title="告訴音蝠哪裡判斷錯了"):
    correction = discord.ui.TextInput(
        label="簡單說明正確情況",
        placeholder="例如：這是前一個候選的後續，應該合併；或：負責人不是他；或：這根本不是任務",
        style=discord.TextStyle.paragraph,
        min_length=2,
        max_length=800,
        required=True,
    )

    def __init__(self, cog: "TaskDetect", candidate_id: int):
        super().__init__()
        self.cog = cog
        self.candidate_id = int(candidate_id)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.candidate_correction_feedback(
            interaction,
            self.candidate_id,
            str(self.correction.value or "").strip(),
        )


class CandidateActionView(discord.ui.View):
    def __init__(self, cog: "TaskDetect", candidate_id: int):
        super().__init__(timeout=None)
        self.cog = cog
        self.candidate_id = int(candidate_id)

        direct = discord.ui.Button(
            label="直接建立",
            style=discord.ButtonStyle.success,
            emoji="✅",
            custom_id=f"taskdetect:create:{self.candidate_id}",
            row=0,
        )
        edit = discord.ui.Button(
            label="補充／修改後建立",
            style=discord.ButtonStyle.primary,
            emoji="✏️",
            custom_id=f"taskdetect:edit:{self.candidate_id}",
            row=0,
        )
        relate = discord.ui.Button(
            label="歸入既有任務",
            style=discord.ButtonStyle.secondary,
            emoji="🔗",
            custom_id=f"taskdetect:relate:{self.candidate_id}",
            row=0,
        )
        ignore = discord.ui.Button(
            label="忽略",
            style=discord.ButtonStyle.secondary,
            emoji="🗑️",
            custom_id=f"taskdetect:ignore:{self.candidate_id}",
            row=0,
        )
        good = discord.ui.Button(
            label="判斷正確",
            style=discord.ButtonStyle.secondary,
            emoji="👍",
            custom_id=f"taskdetect:feedback_good:{self.candidate_id}",
            row=1,
        )
        bad = discord.ui.Button(
            label="判斷錯誤",
            style=discord.ButtonStyle.secondary,
            emoji="👎",
            custom_id=f"taskdetect:feedback_bad:{self.candidate_id}",
            row=1,
        )

        direct.callback = self._direct
        edit.callback = self._edit
        relate.callback = self._relate
        ignore.callback = self._ignore
        good.callback = self._good
        bad.callback = self._bad

        for item in (direct, edit, relate, ignore, good, bad):
            self.add_item(item)

    async def _direct(self, interaction: discord.Interaction):
        await self.cog.direct_create_candidate(interaction, self.candidate_id)

    async def _edit(self, interaction: discord.Interaction):
        candidate = await self.cog._candidate_by_id(self.candidate_id)
        if not candidate:
            return await interaction.response.send_message("找不到候選任務。", ephemeral=True)
        if not await self.cog._is_candidate_admin(interaction.user.id, candidate["guild_id"]):
            return await interaction.response.send_message("你沒有權限處理這項候選任務。", ephemeral=True)
        if interaction.guild is None:
            return await interaction.response.send_message(
                "候選任務編輯必須在伺服器管理頻道操作。",
                ephemeral=True,
            )
        await interaction.response.send_message(
            "請先選擇這項任務的正式負責人：",
            view=CandidateEditSetupView(self.cog, candidate),
            ephemeral=True,
        )

    async def _relate(self, interaction: discord.Interaction):
        await self.cog.relate_candidate_to_existing(interaction, self.candidate_id)

    async def _ignore(self, interaction: discord.Interaction):
        await self.cog.ignore_candidate(interaction, self.candidate_id)

    async def _good(self, interaction: discord.Interaction):
        await self.cog.candidate_feedback(interaction, self.candidate_id, True)

    async def _bad(self, interaction: discord.Interaction):
        await interaction.response.send_modal(
            CandidateCorrectionModal(self.cog, self.candidate_id)
        )


def _normalize_task_phrase(text: str) -> str:
    value = re.sub(r"\s+", " ", (text or "").strip())
    if not value:
        return ""
    value = re.sub(r"<@!?\d+>", "", value).strip()
    patterns = [
        (r"^(?:請問)?你(?:可以|能不能|能否|方便)(.+?)(?:嗎|嘛|呢)?[？?]?$", r"\1"),
        (r"^(.+?)你(?:可以|能不能|能否|方便)(.+?)(?:嗎|嘛|呢)?[？?]?$", r"\2"),
        (r"^(?:麻煩|請|幫忙|幫我|幫我們)\s*", ""),
        (r"(?:可以嗎|能嗎|好嗎|行嗎)[？?]?$", ""),
    ]
    for pat, repl in patterns:
        value = re.sub(pat, repl, value, flags=re.IGNORECASE).strip()
    value = re.sub(r"^[，,。.!！?？：:\s]+|[，,。.!！?？：:\s]+$", "", value)
    return _clip(value, 90)

def _rule_task_summary(text: str) -> tuple[str, str]:
    cleaned = _normalize_task_phrase(text)
    if not cleaned:
        return "待補任務名稱", _clip((text or "").strip(), 1200)
    return _clip(cleaned, 80), _clip(cleaned, 1200)



class ForceMissReviewView(discord.ui.View):
    def __init__(self, cog: "TaskDetect", guild_id: int, channel_id: int, message_id: int):
        super().__init__(timeout=600)
        self.cog = cog
        self.guild_id = int(guild_id)
        self.channel_id = int(channel_id)
        self.message_id = int(message_id)

    @discord.ui.button(label="其實應該形成候選", style=discord.ButtonStyle.success, emoji="✅")
    async def positive(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.force_miss_feedback(
            interaction,
            guild_id=self.guild_id,
            channel_id=self.channel_id,
            message_id=self.message_id,
            should_be_candidate=True,
        )
        self.stop()

    @discord.ui.button(label="確實不是任務", style=discord.ButtonStyle.secondary, emoji="❌")
    async def negative(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.force_miss_feedback(
            interaction,
            guild_id=self.guild_id,
            channel_id=self.channel_id,
            message_id=self.message_id,
            should_be_candidate=False,
        )
        self.stop()


class TaskDetect(commands.Cog):

    async def force_miss_feedback(
        self,
        interaction: discord.Interaction,
        *,
        guild_id: int,
        channel_id: int,
        message_id: int,
        should_be_candidate: bool,
    ):
        if not await self._is_candidate_admin(interaction.user.id, guild_id):
            return await interaction.response.send_message("你沒有權限校正任務偵測。", ephemeral=True)

        guild = self.bot.get_guild(int(guild_id))
        if not guild:
            return await interaction.response.send_message("找不到伺服器。", ephemeral=True)
        channel = guild.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(int(channel_id))
            except Exception:
                return await interaction.response.send_message("找不到訊息所在頻道。", ephemeral=True)
        try:
            target = await channel.fetch_message(int(message_id))
        except Exception:
            return await interaction.response.send_message("無法讀取原始訊息。", ephemeral=True)

        await interaction.response.defer(ephemeral=True)

        # 重新載入「指定訊息為中心」的前後文，人工校正學的是整段，而不是單句。
        self.contexts[int(channel_id)].clear()
        nearby = []
        try:
            async for msg in channel.history(limit=15, before=target, oldest_first=True):
                if not msg.author.bot:
                    nearby.append(msg)
        except Exception:
            pass
        nearby.append(target)
        try:
            async for msg in channel.history(limit=15, after=target, oldest_first=True):
                if not msg.author.bot:
                    nearby.append(msg)
        except Exception:
            pass
        seen = set()
        for msg in nearby:
            if msg.id in seen:
                continue
            seen.add(msg.id)
            self._record_context_message(msg)
        self._cross_time_hints[int(channel_id)] = await self._build_cross_time_hint(target)

        if not should_be_candidate:
            # 管理員才是 ground truth：明確標成負樣本。
            await self._learn_from_analysis(
                message=target,
                analysis={"is_task_candidate": False, "candidate_type": "not_task"},
                source=f"force_admin_negative_{interaction.user.id}",
            )
            await self._record_learning_sample(
                guild_id=guild_id,
                message_id=message_id,
                source_text=target.content or "",
                label="not_task",
                source="force_admin_negative",
                corrected_by=interaction.user.id,
            )
            await self._history_log(
                guild_id=guild_id,
                action="force_admin_negative",
                detail=f"管理員確認強制分析結果：確實不是任務｜{_clip(target.content or '', 260)}",
                actor_id=interaction.user.id,
            )
            return await interaction.followup.send(
                "❌ 已標記為「確實不是任務」，並作為負樣本校正後續偵測。",
                ephemeral=True,
            )

        # AI 漏判時，不再相信該次 false；用規則抽取現有資訊，人工強制建立候選。
        analysis = await self._rules_analysis(target)
        if not analysis:
            analysis = {}
        analysis["is_task_candidate"] = True
        if analysis.get("candidate_type") in {None, "", "not_task"}:
            analysis["candidate_type"] = "new_task"
        analysis["confidence"] = 100
        analysis["decision_state"] = "admin_confirmed_candidate"
        analysis["consensus_state"] = "admin_confirmed"
        analysis["reason"] = "管理員於強制分析後確認：此段其實應形成候選。"

        context = self._context_for_channel(channel_id)
        raw = (target.content or "").strip()
        title = _clip(analysis.get("title") or _normalize_task_phrase(raw) or "待補任務名稱", 80)
        description = _clip(analysis.get("description") or _normalize_task_phrase(raw) or raw or "待補工作內容", 1200)
        assignee_id = int(analysis.get("assignee_id") or 0)
        if not assignee_id:
            mentions = [m for m in target.mentions if not m.bot]
            if mentions:
                assignee_id = int(mentions[0].id)
        if not assignee_id and analysis.get("assignment_mode") == "self_plan":
            assignee_id = int(target.author.id)

        deadline_ts = int(analysis.get("deadline_ts") or 0)
        if not deadline_ts:
            deadline_ts = self._parse_ai_deadline(analysis.get("deadline_local", ""))
        category = (analysis.get("category") or "").strip()
        tags = await self._forum_tags()
        if category and category not in tags:
            category = ""

        related_task_id = int(analysis.get("related_task_id") or 0)
        if not related_task_id:
            related_task_id, _ = await self._find_related_existing_task(
                guild_id=guild_id,
                title=title,
                description=description,
                assignee_id=assignee_id,
            )

        existing_source_candidate = await self._candidate_by_source(message_id)
        if existing_source_candidate and existing_source_candidate.get("status") not in {CANDIDATE_WATCHING, CANDIDATE_NOTIFIED}:
            existing_source_candidate = await self._reactivate_candidate_for_manual_analysis(existing_source_candidate)

        payload = dict(
            guild_id=guild_id,
            channel_id=channel_id,
            source_message_id=message_id,
            source_author_id=int(target.author.id),
            source_text=raw,
            context_text=self._context_text(context),
            title=title,
            description=description,
            deliverables=_clip(analysis.get("deliverables") or "", 1000),
            assignee_id=assignee_id,
            deadline_ts=deadline_ts,
            deadline_source=analysis.get("deadline_source") or ("explicit" if deadline_ts else "missing"),
            category=category,
            confidence=100,
            status=CANDIDATE_WATCHING,
            related_task_id=related_task_id or 0,
            analysis_mode="manual_positive",
            decision_state="admin_confirmed_candidate",
            ai_reason="[manual_positive] 管理員確認此段應形成候選。",
            prefilter_score=100,
            detected_assignee_name=_clip(
                analysis.get("detected_assignee_name") or self._extract_probable_person_name(description) or "",
                40,
            ),
        )
        await self._upsert_candidate(**payload)
        candidate = await self._candidate_by_source(message_id)
        if candidate and candidate.get("status") not in {CANDIDATE_WATCHING, CANDIDATE_NOTIFIED}:
            candidate = await self._reactivate_candidate_for_manual_analysis(candidate)
        if candidate:
            await self._notify_candidate(candidate)

        # 正向校正 Smart Gate：這次不再把 AI 的漏判當負樣本。
        await self._learn_from_analysis(
            message=target,
            analysis={"is_task_candidate": True, "candidate_type": "new_task"},
            source=f"force_admin_positive_{interaction.user.id}",
        )
        await self._record_learning_sample(
            guild_id=guild_id,
            message_id=message_id,
            source_text=raw,
            label="task_candidate",
            source="force_admin_positive",
            corrected_by=interaction.user.id,
        )
        await self._history_log(
            candidate_id=int(candidate["candidate_id"]) if candidate else 0,
            guild_id=guild_id,
            action="force_admin_positive",
            detail=f"管理員修正 AI 漏判：應形成候選｜{_clip(raw, 260)}",
            actor_id=interaction.user.id,
        )
        await interaction.followup.send(
            "✅ 已標記為「其實應該形成候選」。\n"
            "候選任務已送到管理頻道；這次也會作為正樣本，提高相似工作語句後續被偵測的機率。",
            ephemeral=True,
        )

    taskdetect_group = app_commands.Group(name="taskdetect", description="任務自動偵測測試工具")

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.started_ts = _now_ts()
        self.channel_ids = _id_set_from_env("TASK_DETECT_CHANNEL_IDS")
        self.excluded_channel_ids = DEFAULT_TASK_DETECT_EXCLUDED_CHANNEL_IDS | _id_set_from_env("TASK_DETECT_EXCLUDED_CHANNEL_IDS")
        self.admin_ids = _id_set_from_env("TASK_DETECT_ADMIN_USER_IDS")
        self.admin_channel_id = _env_int("TASK_DETECT_ADMIN_CHANNEL_ID", 0)
        self.debug_duplicate_notify = _env_bool("TASK_DETECT_DEBUG_DUPLICATE_NOTIFY", False)
        self.context_limit = max(10, min(100, _env_int("TASK_DETECT_CONTEXT_MESSAGES", 40)))
        self.context_minutes = max(5, _env_int("TASK_DETECT_CONTEXT_MINUTES", 30))
        self.quiet_minutes = max(1, _env_int("TASK_DETECT_QUIET_MINUTES", 5))
        # 提高最終規則判定門檻，降低普通聊天被判定為任務的機率。
        self.threshold = max(30, min(95, _env_int("TASK_DETECT_THRESHOLD", DEFAULT_TASK_DETECT_THRESHOLD)))
        self.ai_enabled = _env_bool("TASK_DETECT_AI_ENABLED", True)
        self.ai_provider = "groq"
        self.ai_api_key = (os.getenv("GROQ_API_KEY") or "").strip()
        self.ai_model = (os.getenv("TASK_DETECT_GROQ_MODEL") or "llama-3.1-8b-instant").strip()
        self.ai_timeout_seconds = max(5, min(60, _env_int("TASK_DETECT_AI_TIMEOUT_SECONDS", 25)))
        self.ai_max_output_tokens = max(1000, min(8000, _env_int("TASK_DETECT_AI_MAX_OUTPUT_TOKENS", 2000)))
        self.ai_debounce_seconds = max(3, min(60, _env_int("TASK_DETECT_AI_DEBOUNCE_SECONDS", 10)))
        # 免費額度與小型 GCE 保護：達上限時直接退回規則判斷，不增加 VM 規格或本機推論負擔。
        self.ai_max_requests_per_day = max(0, _env_int("TASK_DETECT_AI_MAX_REQUESTS_PER_DAY", 100))
        self.ai_max_context_messages = max(6, min(40, _env_int("TASK_DETECT_AI_MAX_CONTEXT_MESSAGES", 20)))
        self.ai_max_input_chars = max(2500, min(20000, _env_int("TASK_DETECT_AI_MAX_INPUT_CHARS", 8000)))
        self.ai_min_request_interval = max(0, min(300, _env_int("TASK_DETECT_AI_MIN_REQUEST_INTERVAL_SECONDS", 15)))
        # AI 前置門檻：先用本機結構訊號判斷「值不值得送 AI」，不是判斷是否正式建立任務。
        self.ai_prefilter_threshold = max(10, min(80, _env_int("TASK_DETECT_AI_PREFILTER_THRESHOLD", DEFAULT_TASK_DETECT_AI_PREFILTER_THRESHOLD)))
        self.open_topic_hours = max(6, min(168, _env_int("TASK_DETECT_OPEN_TOPIC_HOURS", OPEN_TOPIC_DEFAULT_HOURS)))
        self._adaptive_weights: dict[str, int] = {}
        self._last_ai_request_ts = 0
        self._last_ai_error = ""
        self._last_ai_attempted = False
        self._cross_time_hints: dict[int, dict] = {}
        self.contexts: dict[int, deque] = defaultdict(lambda: deque(maxlen=self.context_limit))
        self._debounce_jobs: dict[int, asyncio.Task] = {}
        self._pending_reaction: dict[int, dict] = {}
        self.candidate_watcher.start()

    async def cog_load(self):
        await self._init_tables()
        await self._load_adaptive_weights()
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT candidate_id, admin_message_id FROM task_detect_candidates WHERE status = ? AND admin_message_id > 0",
                (CANDIDATE_NOTIFIED,),
            )
            rows = await cur.fetchall()
        for row in rows:
            try:
                self.bot.add_view(CandidateActionView(self, int(row["candidate_id"])), message_id=int(row["admin_message_id"]))
            except Exception:
                pass

    def cog_unload(self):
        self.candidate_watcher.cancel()
        for job in self._debounce_jobs.values():
            if not job.done():
                job.cancel()
        self._debounce_jobs.clear()

    async def _init_tables(self):
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS task_detect_candidates (
                    candidate_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    source_message_id INTEGER NOT NULL,
                    source_author_id INTEGER NOT NULL DEFAULT 0,
                    source_text TEXT NOT NULL DEFAULT '',
                    context_text TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    deliverables TEXT NOT NULL DEFAULT '',
                    assignee_id INTEGER NOT NULL DEFAULT 0,
                    deadline_ts INTEGER NOT NULL DEFAULT 0,
                    deadline_source TEXT NOT NULL DEFAULT 'missing',
                    category TEXT NOT NULL DEFAULT '',
                    confidence INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'watching',
                    related_task_id INTEGER NOT NULL DEFAULT 0,
                    notify_after_ts INTEGER NOT NULL DEFAULT 0,
                    admin_user_id INTEGER NOT NULL DEFAULT 0,
                    admin_message_id INTEGER NOT NULL DEFAULT 0,
                    created_task_id INTEGER NOT NULL DEFAULT 0,
                    created_ts INTEGER NOT NULL DEFAULT 0,
                    updated_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            cur = await db.execute("PRAGMA table_info(task_detect_candidates)")
            columns = {row[1] for row in await cur.fetchall()}
            migrations = {
                "analysis_mode": "TEXT NOT NULL DEFAULT 'rules'",
                "decision_state": "TEXT NOT NULL DEFAULT ''",
                "ai_reason": "TEXT NOT NULL DEFAULT ''",
                "prefilter_score": "INTEGER NOT NULL DEFAULT 0",
                "detected_assignee_name": "TEXT NOT NULL DEFAULT ''",
                "admin_channel_id": "INTEGER NOT NULL DEFAULT 0",
                "last_update_note": "TEXT NOT NULL DEFAULT ''",
                "last_update_ts": "INTEGER NOT NULL DEFAULT 0",
            }
            for column, ddl in migrations.items():
                if column not in columns:
                    await db.execute(f"ALTER TABLE task_detect_candidates ADD COLUMN {column} {ddl}")

            await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_task_detect_source ON task_detect_candidates(source_message_id)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_task_detect_status_notify ON task_detect_candidates(status, notify_after_ts)")
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS task_detect_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    candidate_id INTEGER NOT NULL DEFAULT 0,
                    guild_id INTEGER NOT NULL DEFAULT 0,
                    action TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '',
                    actor_id INTEGER NOT NULL DEFAULT 0,
                    created_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS task_detect_open_topics (
                    topic_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL DEFAULT 0,
                    channel_id INTEGER NOT NULL DEFAULT 0,
                    source_message_id INTEGER NOT NULL DEFAULT 0,
                    source_author_id INTEGER NOT NULL DEFAULT 0,
                    possible_assignee_id INTEGER NOT NULL DEFAULT 0,
                    title TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    deadline_ts INTEGER NOT NULL DEFAULT 0,
                    category TEXT NOT NULL DEFAULT '',
                    assignment_mode TEXT NOT NULL DEFAULT 'discussion',
                    consensus_state TEXT NOT NULL DEFAULT 'discussion',
                    confidence INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_ts INTEGER NOT NULL DEFAULT 0,
                    last_activity_ts INTEGER NOT NULL DEFAULT 0,
                    expires_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute("CREATE INDEX IF NOT EXISTS idx_task_detect_open_topics_assignee ON task_detect_open_topics(guild_id, possible_assignee_id, status, expires_ts)")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_task_detect_open_topics_source ON task_detect_open_topics(source_message_id, status)")
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS task_detect_member_aliases (
                    guild_id INTEGER NOT NULL,
                    alias TEXT NOT NULL COLLATE NOCASE,
                    user_id INTEGER NOT NULL,
                    confidence INTEGER NOT NULL DEFAULT 70,
                    evidence_count INTEGER NOT NULL DEFAULT 1,
                    corrected_count INTEGER NOT NULL DEFAULT 0,
                    last_source TEXT NOT NULL DEFAULT '',
                    updated_ts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, alias, user_id)
                )
                """
            )
            await db.execute("CREATE INDEX IF NOT EXISTS idx_task_detect_alias_lookup ON task_detect_member_aliases(guild_id, alias, confidence)")
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS task_detect_pipeline_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL DEFAULT 0,
                    channel_id INTEGER NOT NULL DEFAULT 0,
                    message_id INTEGER NOT NULL DEFAULT 0,
                    author_id INTEGER NOT NULL DEFAULT 0,
                    stage TEXT NOT NULL DEFAULT '',
                    prefilter_score INTEGER NOT NULL DEFAULT 0,
                    prefilter_reasons TEXT NOT NULL DEFAULT '',
                    sent_ai INTEGER NOT NULL DEFAULT 0,
                    ai_candidate_type TEXT NOT NULL DEFAULT '',
                    ai_decision_state TEXT NOT NULL DEFAULT '',
                    ai_assignment_mode TEXT NOT NULL DEFAULT '',
                    ai_confidence INTEGER NOT NULL DEFAULT 0,
                    outcome TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '',
                    created_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute("CREATE INDEX IF NOT EXISTS idx_task_detect_pipeline_recent ON task_detect_pipeline_logs(guild_id, created_ts)")
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS task_detect_learning_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL DEFAULT 0,
                    source_text TEXT NOT NULL DEFAULT '',
                    label TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    corrected_by INTEGER NOT NULL DEFAULT 0,
                    final_task_text TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute("CREATE INDEX IF NOT EXISTS idx_task_detect_learning_samples_recent ON task_detect_learning_samples(guild_id, created_ts)")
            cur = await db.execute("PRAGMA table_info(task_detect_learning_samples)")
            learning_columns = {row[1] for row in await cur.fetchall()}
            if "final_task_text" not in learning_columns:
                await db.execute("ALTER TABLE task_detect_learning_samples ADD COLUMN final_task_text TEXT NOT NULL DEFAULT ''")
            if "metadata_json" not in learning_columns:
                await db.execute("ALTER TABLE task_detect_learning_samples ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}'")
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS task_detect_trigger_learning (
                    trigger_key TEXT PRIMARY KEY,
                    weight INTEGER NOT NULL DEFAULT 0,
                    positive_count INTEGER NOT NULL DEFAULT 0,
                    negative_count INTEGER NOT NULL DEFAULT 0,
                    updated_ts INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS task_detect_ai_usage (
                    usage_date TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    request_count INTEGER NOT NULL DEFAULT 0,
                    input_chars INTEGER NOT NULL DEFAULT 0,
                    updated_ts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (usage_date, provider)
                )
                """
            )
            await db.commit()

    async def _is_candidate_admin(self, user_id: int, guild_id: int) -> bool:
        if int(user_id) in self.admin_ids:
            return True
        guild = self.bot.get_guild(int(guild_id))
        if not guild:
            return False
        member = guild.get_member(int(user_id))
        if member is None:
            try:
                member = await guild.fetch_member(int(user_id))
            except Exception:
                return False
        return bool(member.guild_permissions.manage_guild)

    def _record_context_message(self, message: discord.Message):
        self.contexts[message.channel.id].append(
            {
                "id": int(message.id),
                "author_id": int(message.author.id),
                "author_name": getattr(message.author, "display_name", message.author.name),
                "content": message.content or "",
                "mentions": [int(m.id) for m in message.mentions if not m.bot],
                "ts": int(message.created_at.timestamp()) if message.created_at else _now_ts(),
            }
        )
        cutoff = _now_ts() - self.context_minutes * 60
        while self.contexts[message.channel.id] and self.contexts[message.channel.id][0]["ts"] < cutoff:
            self.contexts[message.channel.id].popleft()

    def _context_for_channel(self, channel_id: int) -> list[dict]:
        cutoff = _now_ts() - self.context_minutes * 60
        return [x for x in self.contexts[channel_id] if x["ts"] >= cutoff]

    async def _forum_tags(self) -> list[str]:
        task_cog = self.bot.get_cog("Task")
        if not task_cog:
            return []
        try:
            forum = await task_cog._forum(force_refresh=True)
            status_names = getattr(__import__("cogs.task", fromlist=["STATUS_TAG_NAME_SET"]), "STATUS_TAG_NAME_SET", set())
            return [t.name for t in forum.available_tags if t.name not in status_names]
        except Exception:
            return []

    async def _guess_category(self, text: str) -> str:
        tags = await self._forum_tags()
        low = (text or "").casefold()
        for tag in tags:
            if tag.casefold() in low:
                return tag
        mapping = {
            "美宣": ("海報", "文宣", "貼文", "宣傳", "ig", "instagram", "設計", "視覺"),
            "活動": ("活動", "場地", "迎新", "成發", "比賽", "社課"),
            "行政": ("會議紀錄", "公文", "申請", "名單", "表單", "行政", "聯絡"),
            "財務": ("報帳", "核銷", "發票", "收據", "經費", "預算", "財務"),
        }
        for wanted, kws in mapping.items():
            if any(k.casefold() in low for k in kws):
                for tag in tags:
                    if wanted in tag or tag in wanted:
                        return tag
        return ""

    def _choose_assignee(self, context: list[dict], source: dict) -> int:
        if source["mentions"]:
            return int(source["mentions"][0])
        if _contains_any(source["content"], ("我來", "我處理", "我負責")):
            return int(source["author_id"])
        if _contains_any(source["content"], COMMIT_WORDS):
            for prev in reversed(context[:-1]):
                if prev["mentions"] and int(source["author_id"]) in prev["mentions"] and _contains_any(prev["content"], TASK_WORDS):
                    return int(source["author_id"])
        for prev in reversed(context):
            if prev["mentions"] and _contains_any(prev["content"], TASK_WORDS):
                return int(prev["mentions"][0])
        return 0

    def _choose_task_message(self, context: list[dict], source: dict) -> dict:
        if _contains_any(source["content"], TASK_WORDS) and len(source["content"].strip()) > 2:
            return source
        for prev in reversed(context[:-1]):
            if _contains_any(prev["content"], TASK_WORDS):
                return prev
        return source

    def _make_title(self, text: str) -> str:
        value = re.sub(r"<@!?\d+>", "", text or "")
        value = re.sub(r"https?://\S+", "", value)
        for phrase in (*DECISION_WORDS, *COMMIT_WORDS):
            value = re.sub(re.escape(phrase), "", value, flags=re.IGNORECASE)
        value = re.sub(r"[，。！？!?,；;]+", " ", value)
        value = re.sub(r"\s+", " ", value).strip(" ：:-")
        return _clip(value or "待補任務名稱", 60)

    def _context_text(self, context: list[dict]) -> str:
        rows = []
        for item in context[-10:]:
            rows.append(f"{item['author_name']}：{item['content']}")
        return _clip("\n".join(rows), 3500)

    def _usage_date_key(self) -> str:
        return datetime.now(TW_TZ).strftime("%Y-%m-%d")

    async def _ai_usage_today(self) -> tuple[int, int]:
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                "SELECT request_count, input_chars FROM task_detect_ai_usage WHERE usage_date=? AND provider=?",
                (self._usage_date_key(), self.ai_provider),
            )
            row = await cur.fetchone()
        return (int(row[0]), int(row[1])) if row else (0, 0)

    async def _reserve_ai_request(self, input_chars: int) -> bool:
        if self.ai_max_requests_per_day <= 0:
            return False
        now = _now_ts()
        if self.ai_min_request_interval and now - self._last_ai_request_ts < self.ai_min_request_interval:
            return False
        usage_date = self._usage_date_key()
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("BEGIN IMMEDIATE")
            cur = await db.execute(
                "SELECT request_count, input_chars FROM task_detect_ai_usage WHERE usage_date=? AND provider=?",
                (usage_date, self.ai_provider),
            )
            row = await cur.fetchone()
            count = int(row[0]) if row else 0
            chars = int(row[1]) if row else 0
            if count >= self.ai_max_requests_per_day:
                await db.rollback()
                return False
            await db.execute(
                """
                INSERT INTO task_detect_ai_usage(usage_date, provider, request_count, input_chars, updated_ts)
                VALUES (?, ?, 1, ?, ?)
                ON CONFLICT(usage_date, provider) DO UPDATE SET
                    request_count = request_count + 1,
                    input_chars = input_chars + excluded.input_chars,
                    updated_ts = excluded.updated_ts
                """,
                (usage_date, self.ai_provider, int(input_chars), now),
            )
            await db.commit()
        self._last_ai_request_ts = now
        return True

    def _trim_text_budget(self, value: str, budget: int) -> str:
        value = value or ""
        if budget <= 0:
            return ""
        return value if len(value) <= budget else value[-budget:]

    async def _history_log(self, *, candidate_id: int = 0, guild_id: int = 0, action: str, detail: str = "", actor_id: int = 0):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO task_detect_history(candidate_id, guild_id, action, detail, actor_id, created_ts) VALUES (?, ?, ?, ?, ?, ?)",
                (int(candidate_id), int(guild_id), _clip(action, 80), _clip(detail, 900), int(actor_id), _now_ts()),
            )
            await db.commit()

    async def _pipeline_log(self, *, message: discord.Message, stage: str, prefilter_score: int = 0, prefilter_reasons: list[str] | None = None, sent_ai: bool = False, analysis: dict | None = None, outcome: str = "", detail: str = ""):
        analysis = analysis or {}
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO task_detect_pipeline_logs(
                    guild_id, channel_id, message_id, author_id, stage, prefilter_score, prefilter_reasons,
                    sent_ai, ai_candidate_type, ai_decision_state, ai_assignment_mode, ai_confidence, outcome, detail, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(message.guild.id if message.guild else 0), int(message.channel.id), int(message.id), int(message.author.id),
                    _clip(stage, 50), int(prefilter_score), _clip("、".join(prefilter_reasons or []), 500), 1 if sent_ai else 0,
                    _clip(str(analysis.get("candidate_type") or ""), 50), _clip(str(analysis.get("decision_state") or ""), 50),
                    _clip(str(analysis.get("assignment_mode") or ""), 50), int(analysis.get("confidence") or 0),
                    _clip(outcome, 80), _clip(detail, 1000), _now_ts(),
                ),
            )
            await db.commit()

    def _adaptive_signal_keys(self, text_value: str, message: discord.Message | None = None, reaction_info: dict | None = None) -> list[str]:
        t = text_value or ""
        keys = []
        if ADAPTIVE_FUTURE_RE.search(t): keys.append("future_time")
        if ADAPTIVE_ACTION_RE.search(t): keys.append("action")
        if ADAPTIVE_ASSIGN_RE.search(t): keys.append("assignment")
        if ADAPTIVE_COMPLETE_RE.search(t): keys.append("completion")
        if message is not None and message.mentions: keys.append("mention")
        if message is not None and getattr(message, "reference", None) and getattr(message.reference, "message_id", None): keys.append("reply")
        if reaction_info: keys.append("reaction")
        if self._local_assignment_mode(t) == "self_plan": keys.append("self_plan")
        return list(dict.fromkeys(keys))


    async def _record_learning_sample(
        self,
        *,
        guild_id: int,
        message_id: int,
        source_text: str,
        label: str,
        source: str,
        corrected_by: int = 0,
        final_task_text: str = "",
        metadata: dict | None = None,
    ):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO task_detect_learning_samples(
                    guild_id, message_id, source_text, label, source,
                    corrected_by, final_task_text, metadata_json, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(guild_id),
                    int(message_id or 0),
                    _clip(source_text or "", 3000),
                    label,
                    _clip(source, 120),
                    int(corrected_by or 0),
                    _clip(final_task_text or "", 3000),
                    json.dumps(metadata or {}, ensure_ascii=False),
                    _now_ts(),
                ),
            )
            await db.commit()


    async def _learning_examples_for_ai(self, guild_id: int, limit: int = 8) -> list[dict]:
        """回傳近期人工校正/正式任務結果給 Groq 作為本伺服器範例。"""
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                """
                SELECT source_text, label, source, final_task_text, metadata_json, created_ts
                FROM task_detect_learning_samples
                WHERE guild_id=?
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(guild_id), max(1, min(20, int(limit)))),
            )
            rows = await cur.fetchall()
        output = []
        for r in reversed(rows):
            try:
                meta = json.loads(r["metadata_json"] or "{}")
            except Exception:
                meta = {}
            output.append(
                {
                    "input_or_context": _clip(r["source_text"] or "", 800),
                    "correct_label": r["label"],
                    "preferred_task_output": _clip(r["final_task_text"] or "", 1000),
                    "source": r["source"],
                    "metadata": meta,
                }
            )
        return output


    async def _active_task_select_options(self, guild_id: int, preferred_task_id: int = 0) -> list[discord.SelectOption]:
        active_statuses = ("pending", "in_progress", "pending_review", "rejected", "overdue")
        placeholders = ",".join("?" for _ in active_statuses)
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                f"""
                SELECT task_id, title, category_tag_name, deadline_ts
                FROM club_tasks
                WHERE guild_id=? AND status IN ({placeholders})
                ORDER BY CASE WHEN task_id=? THEN 0 ELSE 1 END, deadline_ts ASC, task_id DESC
                LIMIT 25
                """,
                (int(guild_id), *active_statuses, int(preferred_task_id or 0)),
            )
            rows = await cur.fetchall()
        options = []
        for row in rows:
            title = _clip(row["title"] or "未命名任務", 85)
            desc = _clip(f"{row['category_tag_name'] or '未分類'}｜{_fmt_dt(row['deadline_ts'])}", 100)
            options.append(
                discord.SelectOption(
                    label=title,
                    value=str(int(row["task_id"])),
                    description=desc,
                )
            )
        return options


    def _formal_task_text(self, task: dict) -> str:
        return (
            f"任務：{task.get('title') or ''}\n"
            f"負責人ID：{int(task.get('assignee_id') or 0)}\n"
            f"分類：{task.get('category_tag_name') or task.get('category') or ''}\n"
            f"期限：{_fmt_dt(task.get('deadline_ts'))}\n"
            f"工作內容：{task.get('description') or ''}\n"
            f"交付項目：{task.get('deliverables') or '無'}"
        )

    async def record_formal_task_learning(
        self,
        *,
        task: dict,
        source: str,
        actor_id: int,
        previous_task: dict | None = None,
    ):
        """正式任務建立/編輯後的統一學習入口。
        Bot 會記住『最後真正採用的任務內容』，讓後續 Groq 參考你的命名、分類、期限與內容整理習慣。
        """
        if not task:
            return
        guild_id = int(task.get("guild_id") or 0)
        if not guild_id:
            return
        final_text = self._formal_task_text(task)
        previous_text = self._formal_task_text(previous_task) if previous_task else ""
        source_text = previous_text or final_text
        label = "task_edit_preference" if previous_task else "formal_task"
        await self._record_learning_sample(
            guild_id=guild_id,
            message_id=0,
            source_text=source_text,
            label=label,
            source=source,
            corrected_by=int(actor_id or 0),
            final_task_text=final_text,
            metadata={
                "task_id": int(task.get("task_id") or 0),
                "thread_id": int(task.get("thread_id") or 0),
                "is_edit": bool(previous_task),
            },
        )

    def _extract_discord_message_links(self, text_value: str) -> list[tuple[int, int, int]]:
        found = re.findall(
            r"discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)",
            (text_value or ""),
        )
        out = []
        seen = set()
        for g, c, m in found:
            tup = (int(g), int(c), int(m))
            if tup not in seen:
                seen.add(tup)
                out.append(tup)
        return out

    async def _load_explicit_context_messages(
        self,
        *,
        guild: discord.Guild,
        primary_channel,
        target: discord.Message,
        context_links: str = "",
        include_between: bool = True,
    ) -> tuple[list[discord.Message], str]:
        """管理員可貼多個訊息連結，明確告訴 Bot 哪些訊息屬於同一件事。
        若全部在同一頻道且 include_between=True，會把最早/最晚連結之間的真人訊息一起納入。
        """
        parsed = self._extract_discord_message_links(context_links)
        exact_messages = [target]
        channel_ids = {int(target.channel.id)}

        for g_id, c_id, m_id in parsed:
            if int(g_id) != int(guild.id):
                continue
            ch = guild.get_channel(int(c_id))
            if ch is None:
                try:
                    ch = await self.bot.fetch_channel(int(c_id))
                except Exception:
                    continue
            try:
                msg = await ch.fetch_message(int(m_id))
            except Exception:
                continue
            if msg.author.bot:
                continue
            exact_messages.append(msg)
            channel_ids.add(int(c_id))

        # 沒手動 context_links：維持自動前後各 15 則。
        if not parsed:
            nearby = []
            try:
                async for msg in primary_channel.history(limit=15, before=target, oldest_first=True):
                    if not msg.author.bot:
                        nearby.append(msg)
            except Exception:
                pass
            nearby.append(target)
            try:
                async for msg in primary_channel.history(limit=15, after=target, oldest_first=True):
                    if not msg.author.bot:
                        nearby.append(msg)
            except Exception:
                pass
            exact_messages = nearby
            mode = "自動前後文（指定訊息前後各最多15則）"
        else:
            mode = f"手動指定前後文（{len(exact_messages)} 個訊息連結）"
            # 同一頻道時，可把最早到最晚之間整段補齊。
            if include_between and len(channel_ids) == 1 and len(exact_messages) >= 2:
                sorted_msgs = sorted(exact_messages, key=lambda m: int(m.id))
                first, last = sorted_msgs[0], sorted_msgs[-1]
                between = [first]
                try:
                    async for msg in primary_channel.history(
                        limit=100,
                        after=first,
                        before=last,
                        oldest_first=True,
                    ):
                        if not msg.author.bot:
                            between.append(msg)
                except Exception:
                    pass
                between.append(last)
                exact_messages = between
                mode += f"＋自動補齊首尾之間訊息（最多100則）"

        unique = {}
        for msg in exact_messages:
            unique[int(msg.id)] = msg
        messages = sorted(unique.values(), key=lambda m: int(m.id))
        return messages, mode

    async def _load_adaptive_weights(self):
        self._adaptive_weights = {}
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("SELECT trigger_key, weight FROM task_detect_trigger_learning")
            for key, weight in await cur.fetchall():
                self._adaptive_weights[str(key)] = int(weight or 0)

    async def _learn_from_analysis(self, *, message: discord.Message, analysis: dict, source: str, reaction_info: dict | None = None):
        context = self._context_for_channel(message.channel.id)
        recent_text = "\n".join(str(x.get("content") or "") for x in context[-8:]) or (message.content or "")
        keys = self._adaptive_signal_keys(recent_text, message=message, reaction_info=reaction_info)
        if not keys:
            return
        positive = bool(analysis.get("is_task_candidate")) and analysis.get("candidate_type") != "not_task"
        now = _now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            for key in keys:
                cur = await db.execute("SELECT weight, positive_count, negative_count FROM task_detect_trigger_learning WHERE trigger_key=?", (key,))
                row = await cur.fetchone()
                old_w, pos, neg = (int(row[0]), int(row[1]), int(row[2])) if row else (0, 0, 0)
                if positive:
                    new_w = min(20, old_w + 2)
                    pos += 1
                else:
                    new_w = max(-8, old_w - 1)
                    neg += 1
                await db.execute(
                    """INSERT INTO task_detect_trigger_learning(trigger_key, weight, positive_count, negative_count, updated_ts)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(trigger_key) DO UPDATE SET weight=excluded.weight, positive_count=excluded.positive_count, negative_count=excluded.negative_count, updated_ts=excluded.updated_ts""",
                    (key, new_w, pos, neg, now),
                )
                self._adaptive_weights[key] = new_w
            await db.commit()
        await self._history_log(guild_id=message.guild.id if message.guild else 0, action="adaptive_learn", detail=f"{source}：{'任務' if positive else '非任務'}；訊號={','.join(keys)}")

    def _strong_gate(self, message: discord.Message, recent_text: str, *, reaction_info: dict | None = None) -> tuple[bool, list[str]]:
        strong = []
        future = bool(ADAPTIVE_FUTURE_RE.search(recent_text))
        action = bool(ADAPTIVE_ACTION_RE.search(recent_text))
        assign = bool(ADAPTIVE_ASSIGN_RE.search(recent_text))
        if future and action: strong.append("時間詞＋工作動詞")
        if message.mentions and (assign or action): strong.append("@成員＋交辦/工作")
        if self._local_assignment_mode(recent_text) == "self_plan" and (future or action): strong.append("自我規劃")
        if getattr(message, "reference", None) and getattr(message.reference, "message_id", None) and (assign or action): strong.append("Reply承接工作")
        if reaction_info and reaction_info.get("semantic_guess") in {"positive", "negative", "hold"}: strong.append("Reaction承接")
        return bool(strong), strong

    def _prefilter_score(self, message: discord.Message, *, reaction_info: dict | None = None) -> tuple[int, list[str]]:
        """Cheap local relevance gate. It only decides whether the conversation is worth AI analysis."""
        context = self._context_for_channel(message.channel.id)
        recent = context[-8:] if context else []
        texts = [str(x.get("content") or "") for x in recent]
        recent_text = "\n".join(texts)
        score = 0
        reasons = []

        if message.mentions:
            score += 35; reasons.append("@成員")
        if PREFILTER_DATE_RE.search(recent_text):
            score += 25; reasons.append("期限/時間")
        if _contains_any(recent_text, TASK_WORDS):
            score += 20; reasons.append("工作語意")
        if _contains_any(recent_text, DECISION_WORDS) or _contains_any(recent_text, COMMIT_WORDS):
            score += 15; reasons.append("承接/決議")
        if _contains_any(recent_text, HOLD_WORDS):
            score += 10; reasons.append("暫緩/推翻訊號")
        if PREFILTER_DIRECTIVE_RE.search(recent_text):
            score += 20; reasons.append("口語交辦句型")
        if getattr(message, "reference", None) and getattr(message.reference, "message_id", None):
            score += 12; reasons.append("回覆關係")
        author_ids = {int(x.get("author_id") or 0) for x in recent if x.get("author_id")}
        if len(author_ids) >= 2 and len(recent) >= 3:
            score += 10; reasons.append("多人連續討論")
        if reaction_info:
            semantic = reaction_info.get("semantic_guess")
            if semantic in {"positive", "negative", "hold"}:
                score += 25; reasons.append(f"Reaction:{semantic}")
            if reaction_info.get("open_topic"):
                score += 30; reasons.append("跨時段Reaction承接")
        local_mode = self._local_assignment_mode(recent_text)
        if local_mode == "self_plan":
            score += 28; reasons.append("自我規劃工作")
        elif local_mode == "question":
            score += 18; reasons.append("詢問式交辦")
        elif local_mode == "direct":
            score += 18; reasons.append("直接交辦")
        hint = self._cross_time_hints.get(int(message.channel.id)) or {}
        if hint.get("reply_original") or hint.get("open_topics"):
            score += 30; reasons.append("跨時段上下文")
        # 根據管理員強制分析／後續處理結果做本機自我校正；只調整訊號權重，不讓模型自行改程式。
        adaptive_keys = self._adaptive_signal_keys(recent_text, message=message, reaction_info=reaction_info)
        for key in adaptive_keys:
            bonus = int(self._adaptive_weights.get(key, 0))
            if bonus:
                score += bonus
                reasons.append(f"學習:{key}{bonus:+d}")
        # 若最近談話明顯提到現有任務標題中的關鍵片段，也值得送 AI 判斷是否為 follow-up。
        return min(100, max(0, score)), reasons

    async def _upsert_open_topic(self, *, message: discord.Message, title: str, summary: str, possible_assignee_id: int = 0, deadline_ts: int = 0, category: str = "", assignment_mode: str = "discussion", consensus_state: str = "discussion", confidence: int = 0) -> int:
        now = _now_ts()
        expires = now + self.open_topic_hours * 3600
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                """
                SELECT * FROM task_detect_open_topics
                WHERE guild_id=? AND channel_id=? AND status='open' AND expires_ts>?
                  AND ((? > 0 AND possible_assignee_id IN (0, ?)) OR (? = 0 AND source_author_id=?))
                ORDER BY last_activity_ts DESC LIMIT 1
                """,
                (message.guild.id, message.channel.id, now, int(possible_assignee_id), int(possible_assignee_id), int(possible_assignee_id), message.author.id),
            )
            row = await cur.fetchone()
            if row:
                topic_id = int(row['topic_id'])
                await db.execute(
                    """
                    UPDATE task_detect_open_topics SET
                        source_message_id=?, source_author_id=?,
                        possible_assignee_id=CASE WHEN ?>0 THEN ? ELSE possible_assignee_id END,
                        title=CASE WHEN ?!='' THEN ? ELSE title END,
                        summary=CASE WHEN ?!='' THEN ? ELSE summary END,
                        deadline_ts=CASE WHEN ?>0 THEN ? ELSE deadline_ts END,
                        category=CASE WHEN ?!='' THEN ? ELSE category END,
                        assignment_mode=?, consensus_state=?, confidence=?,
                        last_activity_ts=?, expires_ts=?
                    WHERE topic_id=?
                    """,
                    (message.id, message.author.id, possible_assignee_id, possible_assignee_id,
                     title, title, summary, summary, deadline_ts, deadline_ts, category, category,
                     assignment_mode, consensus_state, int(confidence), now, expires, topic_id),
                )
            else:
                cur = await db.execute(
                    """
                    INSERT INTO task_detect_open_topics(
                        guild_id, channel_id, source_message_id, source_author_id, possible_assignee_id,
                        title, summary, deadline_ts, category, assignment_mode, consensus_state,
                        confidence, status, created_ts, last_activity_ts, expires_ts
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)
                    """,
                    (message.guild.id, message.channel.id, message.id, message.author.id, possible_assignee_id,
                     _clip(title, 100), _clip(summary, 1200), int(deadline_ts or 0), _clip(category, 80),
                     assignment_mode, consensus_state, int(confidence), now, now, expires),
                )
                topic_id = int(cur.lastrowid)
            await db.commit()
        return topic_id

    async def _open_topics_for_assignee(self, guild_id: int, user_id: int) -> list[dict]:
        now = _now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("UPDATE task_detect_open_topics SET status='expired' WHERE status='open' AND expires_ts<=?", (now,))
            await db.commit()
            cur = await db.execute(
                """
                SELECT * FROM task_detect_open_topics
                WHERE guild_id=? AND possible_assignee_id=? AND status='open' AND expires_ts>?
                ORDER BY last_activity_ts DESC LIMIT 5
                """,
                (int(guild_id), int(user_id), now),
            )
            return [dict(r) for r in await cur.fetchall()]

    async def _open_topic_by_source(self, message_id: int) -> dict | None:
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM task_detect_open_topics WHERE source_message_id=? AND status='open' AND expires_ts>? ORDER BY last_activity_ts DESC LIMIT 1",
                (int(message_id), _now_ts()),
            )
            row = await cur.fetchone()
            return dict(row) if row else None

    async def _build_cross_time_hint(self, message: discord.Message) -> dict:
        hint = {"reply_original": None, "open_topics": [], "ambiguous": False}
        ref = getattr(message, 'reference', None)
        if ref and getattr(ref, 'message_id', None):
            try:
                original = await message.channel.fetch_message(int(ref.message_id))
                hint['reply_original'] = {
                    'message_id': int(original.id),
                    'author_id': int(original.author.id),
                    'author_name': getattr(original.author, 'display_name', original.author.name),
                    'content': _clip(original.content or '', 1200),
                    'mentions': [int(m.id) for m in original.mentions if not m.bot],
                }
            except Exception:
                pass
        topics = await self._open_topics_for_assignee(message.guild.id, message.author.id)
        if len(topics) == 1:
            t = topics[0]
            hint['open_topics'] = [{k: t.get(k) for k in ('topic_id','title','summary','deadline_ts','category','assignment_mode','consensus_state','possible_assignee_id','source_message_id')}]
        elif len(topics) > 1:
            hint['ambiguous'] = True
            hint['open_topics'] = [{k: t.get(k) for k in ('topic_id','title','summary','deadline_ts','assignment_mode','consensus_state','source_message_id')} for t in topics[:3]]
        return hint

    def _local_assignment_mode(self, text: str) -> str:
        t = (text or '').strip()
        if re.search(r'(?:可以|能不能|能否|方便|要不要|願不願意).{0,16}(?:做|處理|改|整理|負責|幫|確認|聯絡)', t):
            return 'question'
        if re.search(r'(?:我要|我來|我再|我之後|我下週|我下禮拜|來做個|來整理|來記錄|我會).{0,24}(?:做|整理|記錄|處理|確認|統整|準備|聯絡|寫|改|弄)', t):
            return 'self_plan'
        if re.search(r'(?:麻煩|請|交給|負責|處理一下|改一下|弄一下|完成|記得|幫忙).{0,40}', t):
            return 'direct'
        return 'discussion'

    def _local_consensus_state(self, text: str) -> str:
        t = (text or '').strip()
        if _contains_any(t, HOLD_WORDS):
            return 'hold'
        if re.search(r'(?:確定|就這樣|照這個|照這版|定案|那就|沒問題|就照)', t):
            return 'explicit'
        if re.search(r'(?:也可以|應該可以|好像可以|可能|不然|要不要|我以為|你以為)', t):
            return 'possible_misalignment'
        return 'discussion'

    async def _learn_member_alias(self, guild_id: int, alias: str, user_id: int, *, source: str, correction: bool = False):
        alias = re.sub(r"^[＠@\s]+|[，,。.!！?？:：\s]+$", "", (alias or "").strip())
        if not alias or len(alias) < 2 or len(alias) > 24 or not user_id:
            return
        now = _now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                "SELECT confidence, evidence_count, corrected_count FROM task_detect_member_aliases WHERE guild_id=? AND alias=? AND user_id=?",
                (int(guild_id), alias, int(user_id)),
            )
            row = await cur.fetchone()
            if row:
                confidence = min(98, int(row[0]) + (15 if correction else 6))
                evidence = int(row[1]) + 1
                corrected = int(row[2]) + (1 if correction else 0)
                await db.execute(
                    "UPDATE task_detect_member_aliases SET confidence=?, evidence_count=?, corrected_count=?, last_source=?, updated_ts=? WHERE guild_id=? AND alias=? AND user_id=?",
                    (confidence, evidence, corrected, _clip(source, 80), now, int(guild_id), alias, int(user_id)),
                )
            else:
                await db.execute(
                    "INSERT INTO task_detect_member_aliases(guild_id, alias, user_id, confidence, evidence_count, corrected_count, last_source, updated_ts) VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
                    (int(guild_id), alias, int(user_id), 82 if correction else 68, 1 if correction else 0, _clip(source, 80), now),
                )
            # 同一 alias 被管理員明確修正到別人時，降低舊對應信心，但不刪資料。
            if correction:
                await db.execute(
                    "UPDATE task_detect_member_aliases SET confidence=MAX(10, confidence-25), updated_ts=? WHERE guild_id=? AND alias=? AND user_id<>?",
                    (now, int(guild_id), alias, int(user_id)),
                )
            await db.commit()

    async def _alias_candidates_from_text(self, guild_id: int, text: str) -> list[dict]:
        low = (text or "").casefold()
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                "SELECT alias, user_id, confidence, evidence_count FROM task_detect_member_aliases WHERE guild_id=? AND confidence>=55 ORDER BY confidence DESC, evidence_count DESC LIMIT 200",
                (int(guild_id),),
            )
            rows = await cur.fetchall()
        found = []
        for alias, user_id, confidence, evidence_count in rows:
            if alias and alias.casefold() in low:
                found.append({"alias": alias, "user_id": int(user_id), "confidence": int(confidence), "evidence_count": int(evidence_count)})
        return found[:12]

    def _extract_probable_person_name(self, text: str) -> str:
        t = (text or "").strip()
        # 保守抓「名字 + 交辦語句」；只拿來學習/提示，不直接永久認定。
        patterns = [
            r"(?:^|[，,。\s])([\u4e00-\u9fffA-Za-z0-9_]{2,12})(?:你|妳)?(?:麻煩|幫忙|幫我|記得|可以|能不能|能否|來|再|先).{0,8}(?:做|處理|改|整理|確認|聯絡|弄|寫|準備)",
            r"(?:^|[，,。\s])([\u4e00-\u9fffA-Za-z0-9_]{2,12})(?:那個|這個|這邊).{0,10}(?:做|處理|改|整理|確認|聯絡|弄)",
        ]
        for pat in patterns:
            m = re.search(pat, t)
            if m:
                name = m.group(1).strip()
                if name not in {"下禮拜","下星期","今天","明天","後天","我們","大家","這個","那個"}:
                    return name
        return ""

    async def _member_candidates_from_text(self, guild: discord.Guild, text: str) -> list[dict]:
        low = (text or '').casefold()
        found = []
        for member in guild.members:
            if member.bot:
                continue
            names = {member.display_name.strip(), member.name.strip()}
            matched = [n for n in names if n and len(n) >= 2 and n.casefold() in low]
            if matched:
                found.append({'user_id': int(member.id), 'display_name': member.display_name, 'matched_name': matched[0]})
            if len(found) >= 12:
                break
        return found

    async def _active_tasks_for_ai(self, guild_id: int) -> list[dict]:
        active_statuses = ("pending", "in_progress", "pending_review", "rejected", "overdue")
        placeholders = ",".join("?" for _ in active_statuses)
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                f"""
                SELECT task_id, title, description, deliverables, assignee_id, deadline_ts, status, category_tag_name
                FROM club_tasks
                WHERE guild_id=? AND status IN ({placeholders})
                ORDER BY updated_ts DESC, created_ts DESC
                LIMIT 40
                """.replace("updated_ts DESC, ", ""),
                (int(guild_id), *active_statuses),
            )
            return [dict(row) for row in await cur.fetchall()]

    async def _ai_analysis(self, message: discord.Message, *, reaction_info: dict | None = None) -> dict | None:
        self._last_ai_error = ""
        self._last_ai_attempted = False
        if not self.ai_enabled:
            self._last_ai_error = "ai_disabled"
            return None
        if not self.ai_api_key:
            self._last_ai_error = "missing_api_key"
            return None
        if not self.ai_model:
            self._last_ai_error = "missing_model"
            return None

        context = self._context_for_channel(message.channel.id)
        if not context:
            self._last_ai_error = "no_context"
            return None
        forum_tags = await self._forum_tags()
        existing_tasks = await self._active_tasks_for_ai(message.guild.id)
        now_local = datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M")

        # 只送最近有限則訊息，並限制總文字量，避免免費 API 與 GCE 對外流量被無限制消耗。
        context_rows = []
        char_budget = max(1000, self.ai_max_input_chars - 2500)
        for item in reversed(context[-self.ai_max_context_messages:]):
            content = _clip(item.get("content", ""), 900)
            row_cost = len(content) + 120
            if context_rows and row_cost > char_budget:
                break
            char_budget -= row_cost
            context_rows.append({
                "message_id": int(item["id"]),
                "author_id": int(item["author_id"]),
                "author_name": item["author_name"],
                "content": content,
                "mentions": [int(x) for x in item.get("mentions", [])],
            })
        context_rows.reverse()

        compact_tasks = []
        for row in existing_tasks[:20]:
            compact_tasks.append({
                "task_id": int(row.get("task_id") or 0),
                "title": _clip(row.get("title") or "", 120),
                "description": _clip(row.get("description") or "", 240),
                "assignee_id": int(row.get("assignee_id") or 0),
                "deadline_ts": int(row.get("deadline_ts") or 0),
                "status": row.get("status") or "",
                "category": row.get("category_tag_name") or "",
            })

        recent_text_for_names = "\n".join(x.get("content", "") for x in context[-self.ai_max_context_messages:])
        member_candidates = await self._member_candidates_from_text(message.guild, recent_text_for_names)
        learned_alias_candidates = await self._alias_candidates_from_text(message.guild.id, recent_text_for_names)
        admin_learning_examples = await self._learning_examples_for_ai(message.guild.id, limit=8)
        cross_time = self._cross_time_hints.get(int(message.channel.id)) or {}
        ai_input = {
            "current_time_taipei": now_local,
            "latest_message_id": int(message.id),
            "latest_author_id": int(message.author.id),
            "conversation": context_rows,
            "reaction_event": reaction_info or {},
            "cross_time_context": cross_time,
            "member_name_candidates": member_candidates,
            "learned_alias_candidates": learned_alias_candidates,
            "admin_learning_examples": admin_learning_examples,
            "available_forum_categories": forum_tags[:25],
            "existing_active_tasks": compact_tasks,
        }
        system_prompt = (
            "你是 Discord 社團行政任務偵測器。閱讀整段繁體中文口語對話，不要只看最後一句，也不要只靠關鍵字。"
            "使用者常把一句話拆成多則訊息，也常用 Discord reaction 或伺服器自訂表情代替『好、收到、同意』。"
            "判斷目前是否形成可追蹤工作；必須採用最後有效結論，較早但已被修改、暫緩、推翻或取消的方案不可建立。"
            "如果只是詢問進度且沒有改變正式任務資料，candidate_type=existing_follow_up；如果對話明確改變既有任務的期限、負責人、分類、任務名稱、工作內容或交付要求，candidate_type=existing_modify，並盡量填 related_task_id；"
            "只有產生明確獨立的新交付成果才算 new_task。related_task_id 的語意判斷優先於單純字面相似度。""對 existing_modify，title、description、assignee_id、deadline_local、category、deliverables 應代表更新後正式任務應採用的值；沒有變更的欄位沿用 existing_active_tasks 原值。reason 要簡短指出變更，例如「期限由星期五改為星期一」。"
            "若仍在提案、討論、腦力激盪，decision_state=discussion；明確暫緩用 hold；取消用 cancelled。"
            "要區分 assignment_mode：direct=直接交辦、question=詢問對方是否承接、self_plan=說話者替自己規劃未來要做的工作、discussion=仍在討論、follow_up=既有任務追蹤。"
            "像『下禮拜來做個記錄，整理社博總共要弄的東西』、『之後整理一下活動要處理的東西』這類自然自我提醒，即使沒有@人、沒有第二人回覆、沒有明確說『任務』，也應視為 self_plan 候選並送管理員確認；此時 latest_author_id 是可能負責人。不要因為缺乏雙方共識就把 self_plan 當普通 discussion 丟掉。"
            "@不是必要條件。若文字直接叫某人的暱稱/顯示名稱，優先參考 member_name_candidates；learned_alias_candidates 是管理員過往修正或明確 mention 情境累積的別名對照，信心高且語境合理時可用來對應 Discord user id。"
            "direct 與 question 都不需要等被交辦者回『收到』才通知管理員。question 即使尚未接受，也應 is_task_candidate=true、consensus_state=awaiting_response，讓管理員決定是否建立；後續回覆只用來更新候選信心與狀態，不是候選成立的必要條件。"
            "若對話看起來一方認為已定案、另一方可能只把它當討論，consensus_state=possible_misalignment，仍可 is_task_candidate=true，讓管理員確認，不要擅自視為正式定案。"
            "跨數小時的 Reply、Reaction 或晚回『好、我來』要參考 cross_time_context；若同一人同時有多個 open topics 且無法確定是哪一件，不可亂配對。"
            "若看得出文字中的負責人稱呼/本名/綽號，但無法可靠對到 Discord user id，assignee_id 填 0，並把原稱呼填入 detected_assignee_name，讓管理員修正後系統學習。負責人 id 不確定時禁止亂猜。期限缺少就留空，禁止自己創造日期。"
            "『明天、禮拜六、下週三』可依 current_time_taipei 換算。category 只能從 available_forum_categories 選，不確定留空。"
            "confidence 是『值得送管理員確認的新任務候選』的信心 0-100。""admin_learning_examples 是本伺服器的本地學習案例。correct_label=task_candidate/formal_task/task_edit_preference 表示應視為工作或代表管理員最後真正採用的任務格式；correct_label=not_task 表示不應形成候選。preferred_task_output 若非空，就是管理員最後採用的任務名稱、分類、期限、工作內容與交付項目。請同時學習：什麼內容值得形成候選，以及本伺服器偏好的任務整理方式，但不要機械複製舊案例。""title 與 description 必須是整理後的任務描述，不可原句照抄口語問句。例如『@A 你可以完成社博宣傳詞嗎』應整理為 title=『完成社博宣傳詞』，description=『完成社博宣傳詞』；若對話較長，description 要整合最後有效結論、修改內容、限制與待辦重點，不要保留『你可以…嗎』『這個』『好』等對話腔。title 應簡短、動詞開頭、適合直接顯示在任務牆。"
            "只輸出單一 JSON object，不要 markdown，不要額外解釋。JSON 必須包含："
            "is_task_candidate(boolean), candidate_type(new_task|existing_follow_up|existing_modify|not_task), "
            "decision_state(confirmed|tentative|discussion|hold|cancelled|follow_up|unknown), "
            "assignment_mode(direct|question|self_plan|discussion|follow_up), "
            "consensus_state(explicit|accepted|awaiting_response|possible_misalignment|discussion|hold|cancelled|unknown), confidence(integer), "
            "title(string), description(string), deliverables(string), assignee_id(integer), detected_assignee_name(string), deadline_local(string), "
            "deadline_source(explicit|relative|inferred|missing), category(string), related_task_id(integer), reason(string)。"
        )

        user_content = json.dumps(ai_input, ensure_ascii=False, separators=(",", ":"))
        max_user_chars = max(1500, self.ai_max_input_chars - len(system_prompt))
        if len(user_content) > max_user_chars:
            # 最後一道保護；保留尾端通常包含最新決議。
            user_content = self._trim_text_budget(user_content, max_user_chars)

        total_chars = len(system_prompt) + len(user_content)
        if not await self._reserve_ai_request(total_chars):
            self._last_ai_error = "local_free_usage_guard"
            logging.info("task detect Groq skipped by local free-usage guard; falling back to rules")
            return None

        self._last_ai_attempted = True

        response_schema = {
            "type": "object",
            "properties": {
                "is_task_candidate": {"type": "boolean"},
                "candidate_type": {"type": "string", "enum": ["new_task", "existing_follow_up", "existing_modify", "not_task"]},
                "decision_state": {"type": "string", "enum": ["confirmed", "tentative", "discussion", "hold", "cancelled", "follow_up", "unknown"]},
                "assignment_mode": {"type": "string", "enum": ["direct", "question", "self_plan", "discussion", "follow_up"]},
                "consensus_state": {"type": "string", "enum": ["explicit", "accepted", "awaiting_response", "possible_misalignment", "discussion", "hold", "cancelled", "unknown"]},
                "confidence": {"type": "integer", "minimum": 0, "maximum": 100},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "deliverables": {"type": "string"},
                "assignee_id": {"type": "integer"},
                "detected_assignee_name": {"type": "string"},
                "deadline_local": {"type": "string"},
                "deadline_source": {"type": "string", "enum": ["explicit", "relative", "inferred", "missing"]},
                "category": {"type": "string"},
                "related_task_id": {"type": "integer"},
                "reason": {"type": "string"}
            },
            "required": [
                "is_task_candidate", "candidate_type", "decision_state", "assignment_mode",
                "consensus_state", "confidence", "title", "description", "deliverables",
                "assignee_id", "detected_assignee_name", "deadline_local", "deadline_source",
                "category", "related_task_id", "reason"
            ],
            "additionalProperties": False
        }

        payload = {
            "model": self.ai_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.1,
            "reasoning_effort": "low",
            "reasoning_format": "hidden",
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "task_detection",
                    "strict": True,
                    "schema": response_schema,
                },
            },
            "max_completion_tokens": self.ai_max_output_tokens,
        }
        headers = {"Authorization": f"Bearer {self.ai_api_key}", "Content-Type": "application/json"}
        timeout = aiohttp.ClientTimeout(total=self.ai_timeout_seconds)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload) as resp:
                    body = await resp.text()
                    if resp.status < 200 or resp.status >= 300:
                        reason = f"http_{resp.status}"
                        try:
                            err = json.loads(body or "{}")
                            error_obj = err.get("error") or {}
                            code = str(error_obj.get("code") or "").strip()
                            msg = str(error_obj.get("message") or "").strip()
                            if code:
                                reason += f":{code}"
                            if msg:
                                reason += f":{_clip(msg, 220)}"
                        except Exception:
                            pass
                        self._last_ai_error = reason
                        logging.warning("task detect Groq HTTP %s: %s", resp.status, _clip(body, 800))
                        return None
                    data = json.loads(body)
        except asyncio.TimeoutError:
            self._last_ai_error = "timeout"
            logging.warning("task detect Groq timeout; falling back to rules")
            return None
        except Exception as exc:
            self._last_ai_error = f"request_exception:{type(exc).__name__}"
            logging.exception("task detect Groq request failed; falling back to rules")
            return None

        try:
            output_text = data["choices"][0]["message"]["content"] or ""
            result = json.loads(output_text)
        except Exception:
            self._last_ai_error = "invalid_json_response"
            logging.warning("task detect Groq output was not valid JSON: %s", _clip(str(data), 800))
            return None

        required = {
            "is_task_candidate", "candidate_type", "decision_state", "confidence", "title", "description",
            "deliverables", "assignee_id", "deadline_local", "deadline_source", "category", "related_task_id", "reason",
            "assignment_mode", "consensus_state",
        }
        if not isinstance(result, dict) or not required.issubset(result):
            self._last_ai_error = "json_missing_required_fields"
            logging.warning("task detect Groq JSON missing fields: %s", sorted(required - set(result if isinstance(result, dict) else {})))
            return None
        self._last_ai_error = ""
        result["analysis_mode"] = "groq"
        return result

    def _parse_ai_deadline(self, value: str) -> int:
        value = (value or "").strip()
        if not value:
            return 0
        for fmt in ("%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M"):
            try:
                dt = datetime.strptime(value, fmt).replace(tzinfo=TW_TZ)
                return int(dt.timestamp())
            except ValueError:
                continue
        return 0

    async def _rules_analysis(self, message: discord.Message, *, reaction_boost: int = 0) -> dict | None:
        context = self._context_for_channel(message.channel.id)
        source = next((x for x in reversed(context) if x["id"] == message.id), None)
        if source is None:
            source = {
                "id": message.id, "author_id": message.author.id,
                "author_name": getattr(message.author, "display_name", message.author.name),
                "content": message.content or "", "mentions": [m.id for m in message.mentions if not m.bot],
                "ts": _now_ts(),
            }
            context.append(source)

        recent_text = "\n".join(x["content"] for x in context[-8:])
        score = 0
        if _contains_any(source["content"], TASK_WORDS): score += 25
        if source["mentions"]: score += 15
        if _contains_any(recent_text, DECISION_WORDS): score += 15
        if _contains_any(source["content"], COMMIT_WORDS): score += 15
        deadline_ts, deadline_source = _parse_deadline(recent_text)
        if deadline_ts: score += 15
        if reaction_boost: score += reaction_boost
        if _contains_any(recent_text[-500:], HOLD_WORDS): score -= 35
        if _contains_any(source["content"], QUESTION_FOLLOWUP_WORDS): score -= 15
        task_msg = self._choose_task_message(context, source)
        assignment_mode = self._local_assignment_mode(recent_text)
        consensus_state = self._local_consensus_state(recent_text)
        assignee_id = self._choose_assignee(context, source)
        if not assignee_id and assignment_mode == "self_plan":
            assignee_id = int(source["author_id"])
            score += 15
        if assignee_id: score += 10
        if assignment_mode == "self_plan": score += 15
        title, description = _rule_task_summary(task_msg["content"].strip() or source["content"].strip())
        category = await self._guess_category(recent_text)
        if category: score += 5
        score = max(0, min(100, score))
        if score < self.threshold:
            return None
        return {
            "is_task_candidate": True,
            "candidate_type": "new_task",
            "decision_state": "tentative",
            "confidence": score,
            "title": title,
            "description": description,
            "deliverables": "",
            "assignee_id": assignee_id,
            "deadline_ts": deadline_ts or 0,
            "deadline_source": deadline_source,
            "category": category,
            "related_task_id": 0,
            "reason": "Groq 語意判斷未啟用、達本機免費上限或暫時失敗，使用規則備援判斷。",
            "assignment_mode": assignment_mode,
            "consensus_state": consensus_state,
            "analysis_mode": "rules",
        }

    async def _analyze_message(self, message: discord.Message, *, reaction_boost: int = 0, reaction_info: dict | None = None, force_ai: bool = False, learning_source: str = "auto"):
        prefilter_score, prefilter_reasons = self._prefilter_score(message, reaction_info=reaction_info)
        context = self._context_for_channel(message.channel.id)
        recent_text = "\n".join(str(x.get("content") or "") for x in context[-8:]) or (message.content or "")
        strong_pass, strong_reasons = self._strong_gate(message, recent_text, reaction_info=reaction_info)
        if strong_reasons:
            prefilter_reasons.extend([f"直通:{x}" for x in strong_reasons])
        if not force_ai and not strong_pass and prefilter_score < self.ai_prefilter_threshold:
            logging.debug("task detect local prefilter skipped AI: score=%s reasons=%s", prefilter_score, prefilter_reasons)
            await self._pipeline_log(message=message, stage="prefilter", prefilter_score=prefilter_score, prefilter_reasons=prefilter_reasons, sent_ai=False, outcome="skipped", detail="未達前置門檻")
            await self._history_log(guild_id=message.guild.id, action="prefilter_skip", detail=f"score={prefilter_score}｜{'、'.join(prefilter_reasons)}｜{_clip(message.content or '', 180)}")
            return None
        await self._pipeline_log(message=message, stage="prefilter", prefilter_score=prefilter_score, prefilter_reasons=prefilter_reasons, sent_ai=True, outcome="forced" if force_ai else ("strong_pass" if strong_pass else "pass"), detail=_clip(message.content or "", 300))
        ai_result = await self._ai_analysis(message, reaction_info=reaction_info)
        analysis = ai_result or await self._rules_analysis(message, reaction_boost=reaction_boost)

        # V16 最終備援：Smart Gate 已高分時，不允許 AI 失敗後直接 no_result。
        if not analysis and (strong_pass or prefilter_score >= 80):
            source = next(
                (x for x in reversed(context) if x.get("id") == message.id),
                {
                    "id": message.id,
                    "author_id": message.author.id,
                    "author_name": getattr(message.author, "display_name", message.author.name),
                    "content": message.content or "",
                    "mentions": [m.id for m in message.mentions if not m.bot],
                    "ts": _now_ts(),
                },
            )
            task_msg = self._choose_task_message(context, source)
            source_text = (task_msg.get("content") if isinstance(task_msg, dict) else "") or (message.content or "")
            fallback_title, fallback_desc = _rule_task_summary(source_text)
            deadline_ts, deadline_source = _parse_deadline(recent_text)
            assignment_mode = self._local_assignment_mode(recent_text)
            assignee_id = self._choose_assignee(context, source)
            if not assignee_id and assignment_mode == "self_plan":
                assignee_id = int(message.author.id)

            analysis = {
                "is_task_candidate": True,
                "candidate_type": "new_task",
                "decision_state": "tentative",
                "assignment_mode": assignment_mode if assignment_mode in {"direct", "question", "self_plan", "discussion", "follow_up"} else "discussion",
                "consensus_state": self._local_consensus_state(recent_text),
                "confidence": max(self.threshold, 65),
                "title": fallback_title or "待補任務名稱",
                "description": fallback_desc or source_text or "待補工作內容",
                "deliverables": "",
                "assignee_id": int(assignee_id or 0),
                "detected_assignee_name": "",
                "deadline_local": "",
                "deadline_ts": int(deadline_ts or 0),
                "deadline_source": deadline_source or "missing",
                "category": await self._guess_category(recent_text),
                "related_task_id": 0,
                "reason": (
                    f"Groq 未成功產生結果（{self._last_ai_error or 'unknown'}）；"
                    f"但本機 Smart Gate 已達 {prefilter_score} 分"
                    f"{' 且命中強訊號' if strong_pass else ''}，因此啟用最終規則備援候選供管理員確認。"
                ),
                "analysis_mode": "rules_emergency_fallback",
            }

        if not analysis:
            await self._pipeline_log(
                message=message,
                stage="analysis",
                prefilter_score=prefilter_score,
                prefilter_reasons=prefilter_reasons,
                sent_ai=self._last_ai_attempted,
                outcome="no_result",
                detail=f"AI/規則皆未形成結果｜AI狀態：{self._last_ai_error or 'not_attempted'}",
            )
            return None
        await self._pipeline_log(
            message=message,
            stage="analysis",
            prefilter_score=prefilter_score,
            prefilter_reasons=prefilter_reasons,
            sent_ai=self._last_ai_attempted,
            analysis=analysis,
            outcome="analyzed",
            detail=_clip(
                str(analysis.get("reason") or "")
                + (f"｜AI狀態：{self._last_ai_error}" if self._last_ai_error else ""),
                600,
            ),
        )
        if force_ai:
            await self._learn_from_analysis(message=message, analysis=analysis, source=learning_source, reaction_info=reaction_info)

        decision_state = analysis.get("decision_state", "unknown")
        candidate_type = analysis.get("candidate_type", "not_task")
        assignment_mode = analysis.get("assignment_mode", "discussion")
        consensus_state = analysis.get("consensus_state", "unknown")
        confidence = max(0, min(100, int(analysis.get("confidence") or 0)))

        if decision_state in {"hold", "cancelled"} or consensus_state in {"hold", "cancelled"}:
            await self._cancel_related_watching(message.channel.id, analysis.get("description") or message.content or "")
            await self._pipeline_log(message=message, stage="outcome", prefilter_score=prefilter_score, prefilter_reasons=prefilter_reasons, sent_ai=self._last_ai_attempted, analysis=analysis, outcome="cancelled_or_hold", detail="判定為暫緩／取消")
            return CANDIDATE_CANCELLED
        if not analysis.get("is_task_candidate") or candidate_type == "not_task":
            await self._pipeline_log(message=message, stage="outcome", prefilter_score=prefilter_score, prefilter_reasons=prefilter_reasons, sent_ai=self._last_ai_attempted, analysis=analysis, outcome="not_task", detail=_clip(str(analysis.get("reason") or ""), 500))
            return None

        # 詢問式交辦即使尚未收到對方回覆，也要先形成候選通知管理員。
        # 同時保留 open topic，讓後續 Reply / Reaction / 晚回覆能接回同一件事並更新狀態。
        if assignment_mode == "question" and consensus_state == "awaiting_response":
            deadline_ts_tmp = int(analysis.get("deadline_ts") or 0) or self._parse_ai_deadline(analysis.get("deadline_local", ""))
            await self._upsert_open_topic(
                message=message, title=analysis.get("title") or "待承接工作",
                summary=analysis.get("description") or message.content or "",
                possible_assignee_id=int(analysis.get("assignee_id") or 0),
                deadline_ts=deadline_ts_tmp, category=analysis.get("category") or "",
                assignment_mode=assignment_mode, consensus_state=consensus_state, confidence=confidence,
            )
            await self._history_log(
                guild_id=message.guild.id,
                action="question_candidate_before_reply",
                detail=f"詢問式交辦尚未回覆，但仍送管理員確認：{_clip(analysis.get('description') or message.content or '', 260)}",
            )

        # 認知落差是值得管理員確認的訊號，即使仍帶 discussion 語意也不要直接丟掉。
        if decision_state == "discussion" and consensus_state != "possible_misalignment" and assignment_mode != "self_plan" and confidence < max(90, self.threshold + 20):
            return None
        # 自我規劃本來就可能沒有第二人「定案」；只要工作意圖足夠，就送管理員確認，不要求 explicit consensus。
        if assignment_mode == "self_plan" and confidence < max(45, self.threshold - 10):
            return None
        if decision_state == "tentative" and confidence < min(95, self.threshold + 10):
            return None
        if confidence < self.threshold:
            return None

        context = self._context_for_channel(message.channel.id)
        deadline_ts = int(analysis.get("deadline_ts") or 0)
        if not deadline_ts:
            deadline_ts = self._parse_ai_deadline(analysis.get("deadline_local", ""))
        deadline_source = analysis.get("deadline_source") or ("explicit" if deadline_ts else "missing")
        category = (analysis.get("category") or "").strip()
        tags = await self._forum_tags()
        if category and category not in tags:
            category = ""
        assignee_id = int(analysis.get("assignee_id") or 0)
        if not assignee_id and assignment_mode == "self_plan":
            assignee_id = int(message.author.id)
        # 明確 @ 與文字稱呼同時出現時，作為弱證據自動學習；管理員修正的權重更高。
        probable_name = self._extract_probable_person_name(message.content or "")
        if probable_name and len(message.mentions) == 1 and not message.mentions[0].bot:
            await self._learn_member_alias(message.guild.id, probable_name, int(message.mentions[0].id), source="mention_context", correction=False)
        title = _clip(analysis.get("title") or "待補任務名稱", 80)
        description = _clip(analysis.get("description") or message.content or "", 1200)
        if analysis.get("analysis_mode") == "rules":
            rule_title, rule_desc = _rule_task_summary(description or message.content or "")
            title = rule_title or title
            description = rule_desc or description
        deliverables = _clip(analysis.get("deliverables") or "", 1000)
        related_task_id = int(analysis.get("related_task_id") or 0)

        if candidate_type == "existing_follow_up" and related_task_id:
            # 正式模式可靜默去重；測試模式仍送候選卡讓管理員校正。
            if self.debug_duplicate_notify:
                status = CANDIDATE_WATCHING
                decision_state = "debug_existing_follow_up"
                analysis["decision_state"] = decision_state
                analysis["consensus_state"] = "debug_review"
                analysis["reason"] = "[測試模式] AI 判定為 existing_follow_up；仍送管理頻道供管理員確認／修正。"
            else:
                status = CANDIDATE_DUPLICATE
        else:
            if not related_task_id:
                related_task_id, similarity = await self._find_related_existing_task(
                    guild_id=message.guild.id, title=title, description=description, assignee_id=assignee_id
                )
            else:
                similarity = 0.0
            status = CANDIDATE_WATCHING

        payload = dict(
            guild_id=message.guild.id,
            channel_id=message.channel.id,
            source_message_id=message.id,
            source_author_id=message.author.id,
            source_text=message.content or "",
            context_text=self._context_text(context),
            title=title,
            description=description,
            deliverables=deliverables,
            assignee_id=assignee_id,
            deadline_ts=deadline_ts,
            deadline_source=deadline_source,
            category=category,
            confidence=confidence,
            status=status,
            related_task_id=related_task_id or 0,
            analysis_mode=analysis.get("analysis_mode", "rules"),
            decision_state=decision_state,
            ai_reason=_clip(f"[{assignment_mode}/{consensus_state}] {analysis.get('reason') or ''}", 500),
            prefilter_score=prefilter_score,
            detected_assignee_name=_clip(analysis.get("detected_assignee_name") or self._extract_probable_person_name(description) or "", 40),
        )

        if status == CANDIDATE_WATCHING:
            existing, merge_score = await self._find_merge_candidate(
                guild_id=message.guild.id, channel_id=message.channel.id,
                assignee_id=assignee_id, title=title, description=description,
                related_task_id=related_task_id,
                source_text=message.content or "",
                context_text=self._context_text(context),
            )
            if existing:
                await self._merge_candidate(existing, **payload)
                logging.info("task detect merged message=%s into candidate=%s score=%.2f", message.id, existing["candidate_id"], merge_score)
                await self._pipeline_log(
                    message=message,
                    stage="outcome",
                    prefilter_score=prefilter_score,
                    prefilter_reasons=prefilter_reasons,
                    sent_ai=self._last_ai_attempted,
                    analysis=analysis,
                    outcome="merged_pending_candidate",
                    detail=f"已自動掛回候選 #{existing['candidate_id']}：{existing.get('title') or title}",
                )
                return status
        await self._upsert_candidate(**payload)
        await self._pipeline_log(message=message, stage="outcome", prefilter_score=prefilter_score, prefilter_reasons=prefilter_reasons, sent_ai=self._last_ai_attempted, analysis=analysis, outcome=status, detail=f"候選：{title}")
        if status == CANDIDATE_DUPLICATE and candidate_type == "existing_follow_up":
            related_info = await self._existing_task_info(related_task_id)
            related_title = _clip((related_info or {}).get("title") or "未命名任務", 100)
            await self._history_log(
                candidate_id=0, guild_id=message.guild.id, action="ai_follow_up",
                detail=f"AI 判定為既有任務「{related_title}」的追蹤／修改：{_clip(description, 260)}", actor_id=0,
            )
        return status

    def _schedule_analysis(self, message: discord.Message, *, reaction_boost: int = 0, reaction_info: dict | None = None):
        channel_id = int(message.channel.id)
        old = self._debounce_jobs.get(channel_id)
        if old and not old.done():
            old.cancel()
        if reaction_info:
            self._pending_reaction[channel_id] = reaction_info
        self._debounce_jobs[channel_id] = asyncio.create_task(
            self._debounced_analyze(message, reaction_boost=reaction_boost)
        )

    async def _debounced_analyze(self, message: discord.Message, *, reaction_boost: int = 0):
        try:
            await asyncio.sleep(self.ai_debounce_seconds)
            reaction_info = self._pending_reaction.pop(int(message.channel.id), None)
            await self._analyze_message(message, reaction_boost=reaction_boost, reaction_info=reaction_info)
        except asyncio.CancelledError:
            return
        except Exception:
            logging.exception("task detect debounced analysis failed")

    async def _existing_task_info(self, task_id: int) -> dict | None:
        if not task_id:
            return None
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT task_id, title, thread_id, status, assignee_id FROM club_tasks WHERE task_id=? LIMIT 1",
                (int(task_id),),
            )
            row = await cur.fetchone()
            return dict(row) if row else None

    async def _find_related_existing_task(self, *, guild_id: int, title: str, description: str, assignee_id: int) -> tuple[int, float]:
        active_statuses = ("pending", "in_progress", "pending_review", "rejected", "overdue")
        placeholders = ",".join("?" for _ in active_statuses)
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                f"""
                SELECT task_id, title, description, assignee_id
                FROM club_tasks
                WHERE guild_id = ? AND status IN ({placeholders})
                ORDER BY created_ts DESC LIMIT 100
                """,
                (int(guild_id), *active_statuses),
            )
            rows = await cur.fetchall()
        best_id, best_score = 0, 0.0
        candidate_text = f"{title} {description}"
        for row in rows:
            sim = _similarity(candidate_text, f"{row['title']} {row['description']}")
            if assignee_id and int(row["assignee_id"]) == int(assignee_id):
                sim = min(1.0, sim + 0.12)
            if sim > best_score:
                best_id, best_score = int(row["task_id"]), sim
        return best_id, best_score


    def _topic_terms(self, text: str) -> set[str]:
        t = re.sub(r"<@!?\d+>|https?://\S+", " ", (text or "").lower())
        t = re.sub(r"[^\w\u4e00-\u9fff]+", " ", t)
        stop = {
            "完成", "安排", "調整", "修改", "改成", "改為", "確認", "處理", "工作",
            "任務", "時間", "日期", "下禮拜", "下週", "禮拜", "星期", "今天", "明天",
            "可以", "應該", "這個", "那個", "一下", "我們", "你們", "他們",
        }
        terms = set()
        for token in t.split():
            if token in stop:
                continue
            if re.fullmatch(r"[a-z0-9_]+", token):
                if len(token) >= 3:
                    terms.add(token)
                continue
            zh = re.sub(r"[^\u4e00-\u9fff]", "", token)
            for n in (4, 3, 2):
                if len(zh) >= n:
                    for i in range(len(zh) - n + 1):
                        part = zh[i:i+n]
                        if part not in stop:
                            terms.add(part)
        return terms

    def _topic_overlap(self, a: str, b: str) -> float:
        ta, tb = self._topic_terms(a), self._topic_terms(b)
        if not ta or not tb:
            return 0.0
        return len(ta & tb) / max(1, min(len(ta), len(tb)))

    def _looks_like_followup_change(self, text: str) -> bool:
        t = (text or "").strip()
        return bool(re.search(
            r"(?:改|改成|改為|不要.+改|不行|可以|那就|不然|呢|幾|什麼時候|"
            r"中午|早上|下午|晚上|放學|點|時|星期|禮拜|下週|下禮拜|"
            r"期限|時間|日期|負責人|換人|增加|另外還要|不用|取消|先不要)",
            t,
        ))

    async def _find_merge_candidate(
        self, *, guild_id: int, channel_id: int, assignee_id: int,
        title: str, description: str, related_task_id: int = 0,
        source_text: str = "", context_text: str = "",
    ):
        """優先比對尚未處理的 watching/notified 候選。
        測試模式的 duplicate 通知只針對「正式既有任務」，不應讓同一個 pending candidate 重複出卡。
        """
        cutoff = _now_ts() - max(self.context_minutes, 15) * 60
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                """
                SELECT * FROM task_detect_candidates
                WHERE guild_id=? AND channel_id=? AND status IN (?, ?) AND updated_ts>=?
                ORDER BY updated_ts DESC LIMIT 20
                """,
                (int(guild_id), int(channel_id), CANDIDATE_WATCHING, CANDIDATE_NOTIFIED, cutoff),
            )
            rows = [dict(r) for r in await cur.fetchall()]

        candidate_text = f"{title} {description}".strip()
        best = None
        best_score = 0.0
        for row in rows:
            row_assignee = int(row.get("assignee_id") or 0)
            row_related = int(row.get("related_task_id") or 0)

            row_text = f"{row.get('title','')} {row.get('description','')} {row.get('context_text','')}"
            sim = _similarity(candidate_text, f"{row.get('title','')} {row.get('description','')}")
            title_sim = _similarity(title or "", row.get("title", "") or "")
            topic_overlap = self._topic_overlap(
                f"{title} {description} {source_text} {context_text}",
                row_text,
            )
            age = _now_ts() - int(row.get("updated_ts") or 0)
            same_assignee = bool(assignee_id and row_assignee == int(assignee_id))
            different_assignee = bool(assignee_id and row_assignee and int(assignee_id) != row_assignee)
            same_related = bool(related_task_id and row_related and int(related_task_id) == row_related)
            followup_change = self._looks_like_followup_change(
                f"{source_text}\n{description}"
            )

            if same_assignee:
                sim += 0.22
            if same_related:
                sim += 0.35
            if title_sim >= 0.72:
                sim += 0.28
            if topic_overlap >= 0.12:
                sim += min(0.34, topic_overlap)
            if age <= 8 * 60:
                sim += 0.16

            # 不把「回話的人」直接當成新負責人。
            # 若短時間內仍在談同一主題，而且是在協商時間/日期/安排，即使 AI 猜到不同 assignee，
            # 仍優先視為原 Active Topic 的參與者回覆。
            participant_continuation = (
                age <= 30 * 60
                and followup_change
                and (
                    title_sim >= 0.55
                    or topic_overlap >= 0.10
                    or same_related
                )
            )
            active_topic_continuation = (
                age <= 30 * 60
                and followup_change
                and (
                    (same_assignee and (topic_overlap >= 0.08 or title_sim >= 0.32))
                    or participant_continuation
                )
            )

            # 真正明確「另行交辦給另一個人」才降低合併傾向；
            # 單純第二個人參與討論，不足以拆成新候選。
            explicit_new_assignment = bool(
                different_assignee
                and re.search(r"(?:請|麻煩|交給|換|改由|負責).{0,12}(?:<@!?\d+>|你|他|她)", source_text or "")
                and not followup_change
            )
            if explicit_new_assignment:
                sim -= 0.35

            strong_same_pending = (
                (same_assignee and title_sim >= 0.62)
                or same_related
                or active_topic_continuation
            )
            effective = max(
                sim,
                0.88 if active_topic_continuation else (0.78 if strong_same_pending else 0.0),
            )
            if effective > best_score:
                best, best_score = row, effective

        return (best, best_score) if best_score >= 0.42 else (None, best_score)

    async def _merge_candidate(self, existing: dict, **data):
        now = _now_ts()
        notify_after = now + self.quiet_minutes * 60

        changes = []
        new_assignee = int(data.get("assignee_id") or 0)
        old_assignee = int(existing.get("assignee_id") or 0)
        if new_assignee and new_assignee != old_assignee:
            changes.append("補充／更新負責人")
        new_deadline = int(data.get("deadline_ts") or 0)
        old_deadline = int(existing.get("deadline_ts") or 0)
        if new_deadline and new_deadline != old_deadline:
            if old_deadline:
                changes.append(f"期限：{_fmt_dt(old_deadline)} → {_fmt_dt(new_deadline)}")
            else:
                changes.append(f"補充期限：{_fmt_dt(new_deadline)}")
        new_category = (data.get("category") or "").strip()
        old_category = (existing.get("category") or "").strip()
        if new_category and new_category != old_category:
            changes.append(f"分類：{old_category or '未設定'} → {new_category}")
        if (data.get("description") or "").strip() and _similarity(
            data.get("description") or "", existing.get("description") or ""
        ) < 0.92:
            changes.append("工作內容已更新")
        if not changes and self._looks_like_followup_change(
            f"{data.get('source_text') or ''}\n{data.get('description') or ''}"
        ):
            changes.append("偵測到同一任務的後續協商／調整")
        update_note = "；".join(changes[:3]) or "補充新的對話資訊"
        old_desc = (existing.get("description") or "").strip()
        new_desc = (data.get("description") or "").strip()
        # Groq 每次分析本來就會讀完整最近上下文，因此最新的 Groq description
        # 視為「重新摘要整段對話後的最終工作內容」，不需要再額外打一個 AI request。
        if data.get("analysis_mode") == "groq" and new_desc:
            description = _clip(new_desc, 1800)
        else:
            desc_parts = []
            for part in (old_desc, new_desc):
                if part and all(_similarity(part, seen) < 0.80 for seen in desc_parts):
                    desc_parts.append(part)
            description = _clip("\n".join(desc_parts), 1800)
        old_title = (existing.get("title") or "").strip()
        new_title = (data.get("title") or "").strip()
        title = new_title if len(new_title) > len(old_title) else old_title
        old_deliverables = (existing.get("deliverables") or "").strip()
        new_deliverables = (data.get("deliverables") or "").strip()
        deliverables = new_deliverables if len(new_deliverables) > len(old_deliverables) else old_deliverables
        context_text = data.get("context_text") or existing.get("context_text") or ""
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                UPDATE task_detect_candidates SET
                    source_text=?, context_text=?, title=?, description=?, deliverables=?,
                    assignee_id=CASE WHEN ? > 0 THEN ? ELSE assignee_id END,
                    deadline_ts=CASE WHEN ? > 0 THEN ? ELSE deadline_ts END,
                    deadline_source=CASE WHEN ? > 0 THEN ? ELSE deadline_source END,
                    category=CASE WHEN ? != '' THEN ? ELSE category END,
                    confidence=MAX(confidence, ?),
                    related_task_id=CASE WHEN ? > 0 THEN ? ELSE related_task_id END,
                    analysis_mode=?, decision_state=?, ai_reason=?,
                    prefilter_score=MAX(prefilter_score, ?),
                    last_update_note=?, last_update_ts=?,
                    notify_after_ts=?, updated_ts=?
                WHERE candidate_id=?
                """,
                (
                    _clip(data.get("source_text", ""), 1500), _clip(context_text, 4000),
                    _clip(title, 100), _clip(description, 1800), _clip(deliverables, 1000),
                    int(data.get("assignee_id") or 0), int(data.get("assignee_id") or 0),
                    int(data.get("deadline_ts") or 0), int(data.get("deadline_ts") or 0),
                    int(data.get("deadline_ts") or 0), data.get("deadline_source") or "missing",
                    _clip(data.get("category", ""), 100), _clip(data.get("category", ""), 100),
                    int(data.get("confidence") or 0),
                    int(data.get("related_task_id") or 0), int(data.get("related_task_id") or 0),
                    data.get("analysis_mode") or existing.get("analysis_mode") or "rules",
                    data.get("decision_state") or existing.get("decision_state") or "",
                    _clip(data.get("ai_reason") or existing.get("ai_reason") or "", 500),
                    int(data.get("prefilter_score") or 0),
                    _clip(update_note, 300), now,
                    notify_after, now, int(existing["candidate_id"]),
                ),
            )
            await db.commit()
        candidate_id = int(existing["candidate_id"])
        if existing.get("status") == CANDIDATE_NOTIFIED:
            refreshed = await self._candidate_by_id(candidate_id)
            if refreshed:
                await self._notify_candidate(refreshed)
        return candidate_id

    async def _upsert_candidate(self, **data):
        now = _now_ts()
        notify_after = now + self.quiet_minutes * 60
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO task_detect_candidates(
                    guild_id, channel_id, source_message_id, source_author_id, source_text, context_text,
                    title, description, deliverables, assignee_id, deadline_ts, deadline_source, category, confidence,
                    status, related_task_id, analysis_mode, decision_state, ai_reason, prefilter_score, detected_assignee_name,
                    notify_after_ts, created_ts, updated_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_message_id) DO UPDATE SET
                    context_text=excluded.context_text,
                    title=excluded.title,
                    description=excluded.description,
                    deliverables=CASE WHEN excluded.deliverables != '' THEN excluded.deliverables ELSE deliverables END,
                    assignee_id=CASE WHEN excluded.assignee_id > 0 THEN excluded.assignee_id ELSE assignee_id END,
                    deadline_ts=CASE WHEN excluded.deadline_ts > 0 THEN excluded.deadline_ts ELSE deadline_ts END,
                    deadline_source=CASE WHEN excluded.deadline_ts > 0 THEN excluded.deadline_source ELSE deadline_source END,
                    category=CASE WHEN excluded.category != '' THEN excluded.category ELSE category END,
                    confidence=MAX(confidence, excluded.confidence),
                    status=CASE WHEN status='notified' THEN status ELSE excluded.status END,
                    related_task_id=CASE WHEN excluded.related_task_id > 0 THEN excluded.related_task_id ELSE related_task_id END,
                    analysis_mode=excluded.analysis_mode,
                    decision_state=excluded.decision_state,
                    ai_reason=excluded.ai_reason,
                    prefilter_score=MAX(prefilter_score, excluded.prefilter_score),
                    detected_assignee_name=CASE WHEN excluded.detected_assignee_name != '' THEN excluded.detected_assignee_name ELSE detected_assignee_name END,
                    notify_after_ts=excluded.notify_after_ts,
                    updated_ts=excluded.updated_ts
                """,
                (
                    data["guild_id"], data["channel_id"], data["source_message_id"], data["source_author_id"],
                    _clip(data["source_text"], 1500), _clip(data["context_text"], 4000), _clip(data["title"], 100),
                    _clip(data["description"], 1800), _clip(data.get("deliverables") or "", 1000),
                    data["assignee_id"], data["deadline_ts"], data["deadline_source"],
                    _clip(data["category"], 100), data["confidence"], data["status"], data["related_task_id"],
                    data.get("analysis_mode") or "rules", data.get("decision_state") or "",
                    _clip(data.get("ai_reason") or "", 500), int(data.get("prefilter_score") or 0),
                    _clip(data.get("detected_assignee_name") or "", 40), notify_after, now, now,
                ),
            )
            await db.commit()

    async def _fetch_candidate_source_message(self, candidate: dict) -> discord.Message | None:
        guild = self.bot.get_guild(int(candidate.get("guild_id") or 0))
        if not guild:
            return None
        channel = guild.get_channel(int(candidate.get("channel_id") or 0))
        if not channel:
            try:
                channel = await self.bot.fetch_channel(int(candidate.get("channel_id") or 0))
            except Exception:
                return None
        try:
            return await channel.fetch_message(int(candidate.get("source_message_id") or 0))
        except Exception:
            return None

    async def _candidate_by_source(self, message_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM task_detect_candidates WHERE source_message_id=? ORDER BY candidate_id DESC LIMIT 1", (int(message_id),))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def _candidate_by_id(self, candidate_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM task_detect_candidates WHERE candidate_id = ?", (int(candidate_id),))
            row = await cur.fetchone()
            return dict(row) if row else None


    async def _category_select_options(self, guild_id: int) -> list[discord.SelectOption]:
        task_cog = self.bot.get_cog("Task")
        if task_cog is None:
            return []
        try:
            forum = await task_cog._forum(force_refresh=True)
        except Exception:
            logging.exception("failed to load task forum categories")
            return []
        status_names = set(getattr(__import__("cogs.task", fromlist=["STATUS_TAG_NAME_SET"]), "STATUS_TAG_NAME_SET", set()))
        options = []
        for tag in forum.available_tags:
            if tag.name in status_names:
                continue
            options.append(discord.SelectOption(label=_clip(tag.name, 100), value=tag.name))
            if len(options) >= 25:
                break
        return options

    def _candidate_status_text(self, candidate: dict) -> str:
        state = (candidate.get("decision_state") or "").strip()
        if state == "awaiting_response":
            return "等待對方回覆（不影響管理員先建立）"
        if state in {"confirmed", "accepted", "likely_confirmed"}:
            return "已確認／已承接"
        if state in {"hold", "cancelled"}:
            return "暫緩／取消"
        if state == "possible_misalignment":
            return "可能存在認知落差，請管理員確認"
        if state == "debug_existing_follow_up":
            return "🧪 測試模式：AI 判定為既有任務追蹤，仍請管理員確認"
        return "待管理員確認"

    async def _render_candidate_card(self, candidate: dict) -> str:
        source_url = f"https://discord.com/channels/{candidate['guild_id']}/{candidate['channel_id']}/{candidate['source_message_id']}"
        assignee_text = (
            f"<@{candidate['assignee_id']}>"
            if candidate.get("assignee_id")
            else (
                f"「{candidate.get('detected_assignee_name')}」尚未對應 Discord 成員"
                if candidate.get("detected_assignee_name")
                else "未設定"
            )
        )
        lines = [
            "🤖 **偵測到候選任務**",
            f"**任務**：{candidate.get('title') or '未設定'}",
            f"**負責人**：{assignee_text}",
            f"**分類**：{candidate.get('category') or '未設定'}",
            f"**期限**：{_fmt_dt(candidate.get('deadline_ts'))}",
            f"**工作內容**：{_clip(candidate.get('description') or '未設定', 700)}",
            f"**目前狀態**：{self._candidate_status_text(candidate)}",
        ]
        if candidate.get("last_update_note") and int(candidate.get("last_update_ts") or 0):
            lines.append(
                f"**最近更新**：{_fmt_dt(candidate.get('last_update_ts'))}｜{candidate.get('last_update_note')}"
            )
        if candidate.get("related_task_id"):
            related_info = await self._existing_task_info(int(candidate["related_task_id"]))
            if related_info:
                related_title = _clip(related_info.get("title") or "未命名任務", 100)
                lines.append(f"**可能既有任務**：{related_title}")
                if related_info.get("thread_id"):
                    lines.append(f"**既有任務連結**：https://discord.com/channels/{candidate['guild_id']}/{int(related_info['thread_id'])}")
        lines.append(f"**來源**：{source_url}")
        return "\n".join(lines)


    async def _candidate_message(self, candidate: dict):
        channel_id = int(candidate.get("admin_channel_id") or 0)
        message_id = int(candidate.get("admin_message_id") or 0)
        if not channel_id or not message_id:
            return None
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except Exception:
                return None
        try:
            return await channel.fetch_message(message_id)
        except Exception:
            return None

    async def _lock_candidate_card(
        self,
        candidate: dict,
        *,
        result: str,
        actor_id: int = 0,
        task_title: str = "",
        task_url: str = "",
    ):
        """候選進入終態後鎖定原管理卡，避免舊按鈕再次操作。"""
        msg = await self._candidate_message(candidate)
        if not msg:
            return
        base = await self._render_candidate_card(candidate)
        suffix = f"\n**處理結果**：{result}"
        if actor_id:
            suffix += f"\n**處理者**：<@{int(actor_id)}>"
        if task_title:
            suffix += f"\n**正式／既有任務**：{task_title}"
        if task_url:
            suffix += f"\n**任務連結**：{task_url}"
        try:
            await msg.edit(
                content=(base + suffix)[:1950],
                view=None,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            logging.exception("failed to lock processed candidate card")

    async def _reactivate_candidate_for_manual_analysis(self, candidate: dict) -> dict:
        """同一 source_message 曾被處理過時，人工強制校正可重新開啟同一候選，而不是被舊狀態卡死。"""
        cid = int(candidate["candidate_id"])
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                UPDATE task_detect_candidates
                SET status=?, admin_channel_id=0, admin_message_id=0, admin_user_id=0,
                    confidence=100, analysis_mode='manual_positive',
                    decision_state='admin_confirmed_candidate',
                    ai_reason='[manual_positive] 管理員重新開啟已處理過的來源訊息。',
                    updated_ts=?
                WHERE candidate_id=?
                """,
                (CANDIDATE_WATCHING, _now_ts(), cid),
            )
            await db.commit()
        return await self._candidate_by_id(cid)

    async def _notify_candidate(self, candidate: dict):
        guild = self.bot.get_guild(int(candidate["guild_id"]))
        if not guild:
            return
        if not self.admin_channel_id:
            logging.warning("TASK_DETECT_ADMIN_CHANNEL_ID is not configured")
            return
        channel = guild.get_channel(int(self.admin_channel_id))
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(int(self.admin_channel_id))
            except Exception:
                logging.exception("failed to fetch TASK_DETECT_ADMIN_CHANNEL_ID=%s", self.admin_channel_id)
                return
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            logging.warning("TASK_DETECT_ADMIN_CHANNEL_ID is not a text channel/thread")
            return

        card_text = await self._render_candidate_card(candidate)
        view = CandidateActionView(self, int(candidate["candidate_id"]))

        # notified 仍是活候選：後續補到新資訊時直接編輯原卡片，不再重發。
        existing_message_id = int(candidate.get("admin_message_id") or 0)
        existing_channel_id = int(candidate.get("admin_channel_id") or 0)
        if existing_message_id and existing_channel_id == int(channel.id):
            try:
                msg = await channel.fetch_message(existing_message_id)
                await msg.edit(content=card_text, view=view, allowed_mentions=discord.AllowedMentions.none())
                self.bot.add_view(view, message_id=msg.id)
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute(
                        "UPDATE task_detect_candidates SET status=?, admin_channel_id=?, updated_ts=? WHERE candidate_id=?",
                        (CANDIDATE_NOTIFIED, int(channel.id), _now_ts(), int(candidate["candidate_id"])),
                    )
                    await db.commit()
                return
            except Exception:
                logging.exception("failed to edit existing task candidate card; will send a replacement")

        try:
            msg = await channel.send(
                card_text,
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            self.bot.add_view(view, message_id=msg.id)
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    """
                    UPDATE task_detect_candidates
                    SET status=?, admin_user_id=0, admin_channel_id=?, admin_message_id=?, updated_ts=?
                    WHERE candidate_id=?
                    """,
                    (
                        CANDIDATE_NOTIFIED,
                        int(channel.id),
                        int(msg.id),
                        _now_ts(),
                        int(candidate["candidate_id"]),
                    ),
                )
                await db.commit()
        except Exception:
            logging.exception("failed to send task candidate to moderator channel")

    async def _parse_manual_deadline(self, text: str) -> int:
        value = (text or "").strip()
        for fmt in ("%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%m-%d %H:%M", "%m/%d %H:%M"):
            try:
                dt = datetime.strptime(value, fmt)
                if "%Y" not in fmt:
                    dt = dt.replace(year=datetime.now(TW_TZ).year)
                dt = dt.replace(tzinfo=TW_TZ)
                return int(dt.timestamp())
            except ValueError:
                continue
        raise ValueError("期限格式錯誤，請使用 2026-09-03 23:59。")

    async def _create_from_candidate(self, interaction: discord.Interaction, candidate: dict, *, title: str, assignee_id: int, deadline_ts: int, category: str, description: str):
        if not await self._is_candidate_admin(interaction.user.id, candidate["guild_id"]):
            return await interaction.response.send_message("你沒有權限處理這項候選任務。", ephemeral=True)
        if candidate["status"] in {CANDIDATE_CREATED, CANDIDATE_IGNORED, CANDIDATE_CANCELLED}:
            return await interaction.response.send_message("這項候選任務已處理。", ephemeral=True)
        if not all((title.strip(), assignee_id, deadline_ts, category.strip(), description.strip())):
            return await interaction.response.send_message("必要欄位仍不完整，請使用「補充／修改後建立」。", ephemeral=True)
        if deadline_ts <= _now_ts():
            return await interaction.response.send_message("截止時間必須晚於現在。", ephemeral=True)

        task_cog = self.bot.get_cog("Task")
        if not task_cog or not hasattr(task_cog, "create_task_from_values"):
            return await interaction.response.send_message("Task 模組尚未載入候選任務建立橋接功能。", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        try:
            thread = await task_cog.create_task_from_values(
                guild_id=int(candidate["guild_id"]),
                creator_id=int(interaction.user.id),
                title=title.strip(),
                assignee_id=int(assignee_id),
                category=category.strip(),
                deadline_ts=int(deadline_ts),
                description=description.strip(),
                deliverables=(candidate.get("deliverables") or "").strip(),
                reason=f"候選任務 #{candidate['candidate_id']} 由 {interaction.user} 確認建立",
            )
            async with aiosqlite.connect(DB_PATH) as db:
                cur = await db.execute("SELECT task_id FROM club_tasks WHERE thread_id = ?", (int(thread.id),))
                row = await cur.fetchone()
                task_id = int(row[0]) if row else 0
                await db.execute(
                    "UPDATE task_detect_candidates SET status=?, created_task_id=?, updated_ts=? WHERE candidate_id=?",
                    (CANDIDATE_CREATED, task_id, _now_ts(), int(candidate["candidate_id"])),
                )
                await db.commit()
            await self._history_log(candidate_id=candidate["candidate_id"], guild_id=candidate["guild_id"], action="created", detail=f"建立正式任務 #{task_id}", actor_id=interaction.user.id)
            try:
                created_task = await task_cog._task_by_id(task_id) if task_id else None
                if created_task:
                    await self._record_learning_sample(
                        guild_id=int(candidate["guild_id"]),
                        message_id=int(candidate.get("source_message_id") or 0),
                        source_text=(candidate.get("context_text") or candidate.get("source_text") or ""),
                        label="task_candidate",
                        source="candidate_created_final",
                        corrected_by=int(interaction.user.id),
                        final_task_text=self._formal_task_text(created_task),
                        metadata={"candidate_id": int(candidate["candidate_id"]), "task_id": int(task_id)},
                    )
            except Exception:
                logging.exception("failed to record candidate final task learning")
            await self._lock_candidate_card(
                candidate,
                result="已建立正式任務",
                actor_id=interaction.user.id,
                task_title=(created_task["title"] if 'created_task' in locals() and created_task else candidate.get("title", "")),
                task_url=thread.jump_url,
            )
            await interaction.followup.send(f"✅ 已建立正式任務：{thread.mention}", ephemeral=True)
            try:
                await interaction.message.edit(view=None)
            except Exception:
                pass
        except Exception as exc:
            logging.exception("create task from candidate failed")
            await interaction.followup.send(f"建立任務失敗：{exc}", ephemeral=True)

    async def direct_create_candidate(self, interaction: discord.Interaction, candidate_id: int):
        candidate = await self._candidate_by_id(candidate_id)
        if not candidate:
            return await interaction.response.send_message("找不到候選任務。", ephemeral=True)
        await self._create_from_candidate(
            interaction,
            candidate,
            title=candidate["title"], assignee_id=int(candidate["assignee_id"] or 0),
            deadline_ts=int(candidate["deadline_ts"] or 0), category=candidate["category"],
            description=candidate["description"],
        )

    async def finish_candidate_from_modal(self, interaction: discord.Interaction, candidate_id: int, *, title: str, assignee_id: int, deadline_text: str, category: str, description: str):
        candidate = await self._candidate_by_id(candidate_id)
        if not candidate:
            return await interaction.response.send_message("找不到候選任務。", ephemeral=True)
        if not assignee_id:
            return await interaction.response.send_message("請先從成員選單選擇負責人。", ephemeral=True)
        try:
            deadline_ts = await self._parse_manual_deadline(deadline_text)
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        detected_name = (candidate.get("detected_assignee_name") or "").strip()
        if detected_name and int(assignee_id):
            await self._learn_member_alias(candidate["guild_id"], detected_name, int(assignee_id), source="admin_candidate_correction", correction=True)
            await self._history_log(candidate_id=candidate_id, guild_id=candidate["guild_id"], action="alias_learned", detail=f"{detected_name} -> {assignee_id}", actor_id=interaction.user.id)
        # 管理員確認建立是一筆正向學習證據。
        try:
            fake_message = await self._fetch_candidate_source_message(candidate)
            if fake_message:
                await self._learn_from_analysis(message=fake_message, analysis={"is_task_candidate": True, "candidate_type": "new_task"}, source="admin_created")
        except Exception:
            logging.exception("adaptive learning from admin create failed")
        await self._create_from_candidate(
            interaction, candidate, title=title, assignee_id=assignee_id, deadline_ts=deadline_ts,
            category=category, description=description,
        )



    def _classify_correction_text(self, text_value: str) -> str:
        """免費、本機的輕量校正分類；不額外呼叫 Groq。"""
        t = re.sub(r"\s+", "", (text_value or "").lower())
        if re.search(r"(不是任務|根本不是|不算任務|只是聊天|只是討論)", t):
            return "not_task"
        if re.search(r"(合併|同一件|同一個|前一個候選|原本候選|上一個候選|不要新增|重複候選)", t):
            return "merge_pending"
        if re.search(r"(歸入既有|既有任務|原本任務|正式任務)", t):
            return "existing_task_relation"
        if re.search(r"(負責人|指派|不是他負責|人選)", t):
            return "assignee"
        if re.search(r"(期限|日期|時間|幾點|星期|禮拜)", t):
            return "deadline_or_time"
        if re.search(r"(分類|標籤|組別)", t):
            return "category"
        if re.search(r"(標題|名稱|工作內容|內容整理|描述)", t):
            return "content"
        if re.search(r"(新任務|獨立任務|另一件)", t):
            return "should_be_new_task"
        return "freeform"

    async def candidate_correction_feedback(
        self,
        interaction: discord.Interaction,
        candidate_id: int,
        correction_text: str,
    ):
        candidate = await self._candidate_by_id(candidate_id)
        if not candidate:
            return await interaction.response.send_message("找不到候選任務。", ephemeral=True)
        if not await self._is_candidate_admin(interaction.user.id, candidate["guild_id"]):
            return await interaction.response.send_message("你沒有權限提供判斷回饋。", ephemeral=True)

        correction_type = self._classify_correction_text(correction_text)

        # 只有管理員明確說「不是任務」時，才把它當成真正負樣本。
        # 其他錯誤只記錄「判斷哪裡錯」，避免把本來是任務的案例教成 not_task。
        if correction_type == "not_task":
            try:
                src_msg = await self._fetch_candidate_source_message(candidate)
                if src_msg:
                    await self._learn_from_analysis(
                        message=src_msg,
                        analysis={"is_task_candidate": False, "candidate_type": "not_task"},
                        source="admin_feedback_explicit_not_task",
                    )
            except Exception:
                logging.exception("explicit not-task learning failed")
            learning_label = "not_task"
        else:
            learning_label = "candidate_correction"

        await self._record_learning_sample(
            guild_id=int(candidate["guild_id"]),
            message_id=int(candidate.get("source_message_id") or 0),
            source_text=(candidate.get("context_text") or candidate.get("source_text") or ""),
            label=learning_label,
            source=f"candidate_correction:{correction_type}",
            corrected_by=int(interaction.user.id),
            final_task_text="",
            metadata={
                "candidate_id": int(candidate_id),
                "correction_type": correction_type,
                "correction_text": _clip(correction_text, 800),
                "original_title": candidate.get("title") or "",
                "original_assignee_id": int(candidate.get("assignee_id") or 0),
                "original_related_task_id": int(candidate.get("related_task_id") or 0),
            },
        )
        await self._history_log(
            candidate_id=candidate_id,
            guild_id=candidate["guild_id"],
            action=f"feedback_correction:{correction_type}",
            detail=f"管理員修正：{_clip(correction_text, 500)}",
            actor_id=interaction.user.id,
        )

        labels = {
            "not_task": "這不是任務",
            "merge_pending": "應與既有候選合併",
            "existing_task_relation": "應關聯既有正式任務",
            "assignee": "負責人判斷有誤",
            "deadline_or_time": "期限／時間判斷有誤",
            "category": "分類判斷有誤",
            "content": "任務內容整理有誤",
            "should_be_new_task": "其實應是獨立新任務",
            "freeform": "自由文字修正",
        }
        await interaction.response.send_message(
            f"👎 已記錄修正｜**{labels.get(correction_type, correction_type)}**\n"
            f"你的說明：{_clip(correction_text, 500)}\n"
            + (
                "這次會作為明確負樣本。"
                if correction_type == "not_task"
                else "這次不會被錯誤學成「不是任務」，而是保存為判斷修正案例。"
            ),
            ephemeral=True,
        )

    async def candidate_feedback(self, interaction: discord.Interaction, candidate_id: int, correct: bool):
        # V20 起，負向回饋應走 CandidateCorrectionModal；保留此參數只為相容舊 persistent view。
        if not correct:
            return await interaction.response.send_modal(
                CandidateCorrectionModal(self, candidate_id)
            )
        candidate = await self._candidate_by_id(candidate_id)
        if not candidate:
            return await interaction.response.send_message("找不到候選任務。", ephemeral=True)
        if not await self._is_candidate_admin(interaction.user.id, candidate["guild_id"]):
            return await interaction.response.send_message("你沒有權限提供判斷回饋。", ephemeral=True)
        try:
            src_msg = await self._fetch_candidate_source_message(candidate)
            if src_msg:
                await self._learn_from_analysis(
                    message=src_msg,
                    analysis={
                        "is_task_candidate": bool(correct),
                        "candidate_type": "new_task" if correct else "not_task",
                    },
                    source="admin_feedback_correct" if correct else "admin_feedback_wrong",
                )
        except Exception:
            logging.exception("adaptive learning from candidate feedback failed")
        await self._record_learning_sample(
            guild_id=int(candidate["guild_id"]),
            message_id=int(candidate.get("source_message_id") or 0),
            source_text=(candidate.get("context_text") or candidate.get("source_text") or ""),
            label="task_candidate" if correct else "not_task",
            source="candidate_feedback_correct" if correct else "candidate_feedback_wrong",
            corrected_by=int(interaction.user.id),
            final_task_text="",
            metadata={"candidate_id": int(candidate_id)},
        )
        await self._history_log(
            candidate_id=candidate_id,
            guild_id=candidate["guild_id"],
            action="feedback_correct" if correct else "feedback_wrong",
            detail="管理員認為本次任務偵測判斷正確" if correct else "管理員認為本次任務偵測判斷錯誤",
            actor_id=interaction.user.id,
        )
        await interaction.response.send_message(
            "👍 已記錄為正確判斷，會用於後續前置權重校正。"
            if correct else
            "👎 已記錄為錯誤判斷，會降低相似訊號的前置權重。",
            ephemeral=True,
        )

    async def relate_candidate_to_existing(self, interaction: discord.Interaction, candidate_id: int):
        candidate = await self._candidate_by_id(candidate_id)
        if not candidate:
            return await interaction.response.send_message("找不到候選任務。", ephemeral=True)
        if not await self._is_candidate_admin(interaction.user.id, candidate["guild_id"]):
            return await interaction.response.send_message("你沒有權限處理這項候選任務。", ephemeral=True)

        preferred = int(candidate.get("related_task_id") or 0)
        options = await self._active_task_select_options(int(candidate["guild_id"]), preferred_task_id=preferred)
        if not options:
            return await interaction.response.send_message("目前沒有可選擇的未完成既有任務。", ephemeral=True)

        hint = ""
        if preferred:
            related = await self._existing_task_info(preferred)
            if related:
                hint = f"\nAI 原先建議：**{related.get('title') or '未命名任務'}**"
        await interaction.response.send_message(
            "🔗 **選擇既有任務**\n"
            "請由管理員主動選擇要歸入／更新的任務；AI 建議只作為參考，不會自動替你選取。"
            f"{hint}",
            view=ManualExistingTaskSelectView(self, candidate, options),
            ephemeral=True,
        )

    async def finalize_relate_without_update(self, interaction: discord.Interaction, candidate_id: int, task_id: int | None = None):
        candidate = await self._candidate_by_id(candidate_id)
        if not candidate:
            return await interaction.response.send_message("找不到候選任務。", ephemeral=True)
        related_id = int(task_id or candidate.get("related_task_id") or 0)
        if not related_id:
            return await interaction.response.send_message("尚未選擇既有任務。", ephemeral=True)
        related_info = await self._existing_task_info(related_id)
        related_title = _clip((related_info or {}).get("title") or "未命名任務", 100)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE task_detect_candidates SET status=?, related_task_id=?, updated_ts=? WHERE candidate_id=?",
                (CANDIDATE_DUPLICATE, int(related_id), _now_ts(), int(candidate_id)),
            )
            await db.commit()
        await self._history_log(
            candidate_id=candidate_id,
            guild_id=candidate["guild_id"],
            action="linked_existing",
            detail=f"僅歸入既有任務追蹤：{related_title}",
            actor_id=interaction.user.id,
        )
        related_url = ""
        if related_info and related_info.get("thread_id"):
            related_url = f"https://discord.com/channels/{candidate['guild_id']}/{int(related_info['thread_id'])}"
        await self._lock_candidate_card(
            candidate,
            result="已歸入既有任務（僅追蹤）",
            actor_id=interaction.user.id,
            task_title=related_title,
            task_url=related_url,
        )
        await interaction.response.send_message(f"🔗 已歸入既有任務 **{related_title}**，未修改正式任務資料。", ephemeral=True)

    async def apply_candidate_to_existing(
        self,
        interaction: discord.Interaction,
        *,
        candidate_id: int,
        task_id: int,
        title: str,
        assignee_id: int,
        category: str,
        deadline_text: str,
        description: str,
        deliverables: str,
    ):
        candidate = await self._candidate_by_id(candidate_id)
        if not candidate:
            return await interaction.response.send_message("找不到候選任務。", ephemeral=True)
        task_cog = self.bot.get_cog("Task")
        if not task_cog or not hasattr(task_cog, "update_task_from_values"):
            return await interaction.response.send_message("Task 模組尚未載入任務編輯核心。", ephemeral=True)
        try:
            deadline_ts = await self._parse_manual_deadline(deadline_text)
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        try:
            updated = await task_cog.update_task_from_values(
                task_id=int(task_id),
                edited_by=int(interaction.user.id),
                title=title,
                assignee_id=int(assignee_id),
                category=category,
                deadline_ts=int(deadline_ts),
                description=description,
                deliverables=deliverables,
                reason=f"task_detect candidate #{candidate_id} 更新既有任務",
            )
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE task_detect_candidates SET status=?, related_task_id=?, updated_ts=? WHERE candidate_id=?",
                    (CANDIDATE_DUPLICATE, int(task_id), _now_ts(), int(candidate_id)),
                )
                await db.commit()
            await self._history_log(
                candidate_id=candidate_id,
                guild_id=candidate["guild_id"],
                action="updated_existing",
                detail=f"已更新既有任務：{updated['title']}",
                actor_id=interaction.user.id,
            )
            try:
                await self._record_learning_sample(
                    guild_id=int(candidate["guild_id"]),
                    message_id=int(candidate.get("source_message_id") or 0),
                    source_text=(candidate.get("context_text") or candidate.get("source_text") or ""),
                    label="task_edit_preference",
                    source="candidate_updated_existing",
                    corrected_by=int(interaction.user.id),
                    final_task_text=self._formal_task_text(updated),
                    metadata={"candidate_id": int(candidate_id), "task_id": int(task_id)},
                )
            except Exception:
                logging.exception("failed to record existing-task update learning")
            try:
                src = await self._fetch_candidate_source_message(candidate)
                if src:
                    await self._learn_from_analysis(
                        message=src,
                        analysis={"is_task_candidate": True, "candidate_type": "existing_modify"},
                        source="admin_updated_existing",
                    )
            except Exception:
                logging.exception("adaptive learning from existing task update failed")
            await self._lock_candidate_card(
                candidate,
                result="已更新既有任務",
                actor_id=interaction.user.id,
                task_title=updated["title"],
                task_url=updated["thread_url"],
            )
            await interaction.followup.send(f"✏️ 已更新既有任務：**{updated['title']}**\n{updated['thread_url']}", ephemeral=True)
        except Exception as exc:
            logging.exception("update existing task from candidate failed")
            await interaction.followup.send(f"更新既有任務失敗：{exc}", ephemeral=True)


    async def ignore_candidate(self, interaction: discord.Interaction, candidate_id: int):
        candidate = await self._candidate_by_id(candidate_id)
        if not candidate:
            return await interaction.response.send_message("找不到候選任務。", ephemeral=True)
        if not await self._is_candidate_admin(interaction.user.id, candidate["guild_id"]):
            return await interaction.response.send_message("你沒有權限處理這項候選任務。", ephemeral=True)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE task_detect_candidates SET status=?, updated_ts=? WHERE candidate_id=?", (CANDIDATE_IGNORED, _now_ts(), int(candidate_id)))
            await db.commit()
        await self._history_log(candidate_id=candidate_id, guild_id=candidate["guild_id"], action="ignored", detail=candidate.get("ai_reason") or "", actor_id=interaction.user.id)
        try:
            src_msg = await self._fetch_candidate_source_message(candidate)
            if src_msg:
                await self._learn_from_analysis(message=src_msg, analysis={"is_task_candidate": False, "candidate_type": "not_task"}, source="admin_ignored")
        except Exception:
            logging.exception("adaptive learning from admin ignore failed")
        await self._lock_candidate_card(
            candidate,
            result="已忽略",
            actor_id=interaction.user.id,
        )
        await interaction.response.send_message("已忽略這項候選任務。", ephemeral=True)
        try:
            await interaction.message.edit(view=None)
        except Exception:
            pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        # V14：自動偵測只處理 Bot 本次啟動後收到的新訊息；重啟不會掃描舊聊天紀錄。
        try:
            if int(message.created_at.timestamp()) < int(self.started_ts) - 2:
                return
        except Exception:
            pass
        if (
            message.author.bot
            or not message.guild
            or message.channel.id not in self.channel_ids
            or _is_excluded_task_detect_channel(message)
            or _message_targets_bot(message)
        ):
            return
        self._record_context_message(message)
        text = (message.content or "").strip()
        if not text:
            return
        self._cross_time_hints[int(message.channel.id)] = await self._build_cross_time_hint(message)
        # 明確暫緩字詞仍可立即壓掉候選；其餘語意交給 AI 判斷。
        if _contains_any(text, HOLD_WORDS):
            await self._cancel_related_watching(message.channel.id, text)
        # v3 不再要求命中工作關鍵字。每次對話更新後，以短暫 debounce 合併一句一句的聊天，
        # 再把整段上下文交給 AI；AI 不可用時才退回規則判斷。
        self._schedule_analysis(message)

    async def _cancel_related_watching(self, channel_id: int, text: str):
        cutoff = _now_ts() - self.context_minutes * 60
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT candidate_id, title, description, status, admin_channel_id, admin_message_id FROM task_detect_candidates WHERE channel_id=? AND status IN (?, ?) AND created_ts>=?",
                (int(channel_id), CANDIDATE_WATCHING, CANDIDATE_NOTIFIED, cutoff),
            )
            rows = await cur.fetchall()
            for row in rows:
                if _similarity(text, f"{row['title']} {row['description']}") >= 0.20 or len(rows) == 1:
                    await db.execute(
                        "UPDATE task_detect_candidates SET status=?, updated_ts=? WHERE candidate_id=?",
                        (CANDIDATE_CANCELLED, _now_ts(), int(row["candidate_id"])),
                    )
            await db.commit()

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if not payload.guild_id or payload.channel_id not in self.channel_ids or payload.channel_id in self.excluded_channel_ids:
            return
        if self.bot.user and payload.user_id == self.bot.user.id:
            return
        semantic = _emoji_semantic(payload.emoji)
        guild = self.bot.get_guild(int(payload.guild_id))
        channel = guild.get_channel(int(payload.channel_id)) if guild else None
        if not channel:
            return
        try:
            message = await channel.fetch_message(int(payload.message_id))
        except Exception:
            return
        if message.author.bot or _message_targets_bot(message):
            return
        if not any(x["id"] == message.id for x in self.contexts[message.channel.id]):
            self._record_context_message(message)
        if semantic in {"negative", "hold"}:
            await self._cancel_related_watching(message.channel.id, message.content or "")
        boost = 20 if semantic == "positive" and payload.user_id in [m.id for m in message.mentions] else (10 if semantic == "positive" else 0)
        open_topic = await self._open_topic_by_source(int(payload.message_id))
        if open_topic:
            self._cross_time_hints[int(message.channel.id)] = {"reply_original": None, "open_topics": [open_topic], "ambiguous": False}
        self._schedule_analysis(
            message,
            reaction_boost=boost,
            reaction_info={
                "message_id": int(payload.message_id),
                "user_id": int(payload.user_id),
                "emoji": str(payload.emoji),
                "emoji_name": getattr(payload.emoji, "name", "") or "",
                "semantic_guess": semantic,
                "open_topic": {k: open_topic.get(k) for k in ("topic_id","title","summary","possible_assignee_id","deadline_ts","assignment_mode","consensus_state")} if open_topic else None,
            },
        )

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if not payload.guild_id or payload.channel_id not in self.channel_ids or payload.channel_id in self.excluded_channel_ids:
            return
        # 取消正向 Reaction 時不直接刪候選，只把仍在等待中的候選延後，交由後續文字脈絡判斷。
        if _emoji_semantic(payload.emoji) == "positive":
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE task_detect_candidates SET notify_after_ts=?, updated_ts=? WHERE source_message_id=? AND status=?",
                    (_now_ts() + self.quiet_minutes * 60, _now_ts(), int(payload.message_id), CANDIDATE_WATCHING),
                )
                await db.commit()

    async def _consolidate_watching_candidate(self, candidate: dict) -> bool:
        """Merge sibling candidates created from the same recent conversation.

        Returns True when *candidate* was absorbed into another candidate and
        therefore should not be notified.
        """
        cutoff = int(candidate.get("created_ts") or 0) - 15 * 60
        ceiling = int(candidate.get("updated_ts") or _now_ts()) + 15 * 60
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                """
                SELECT * FROM task_detect_candidates
                WHERE guild_id=? AND channel_id=? AND status IN (?, ?) AND candidate_id<>?
                  AND updated_ts BETWEEN ? AND ?
                ORDER BY created_ts ASC
                """,
                (candidate["guild_id"], candidate["channel_id"], CANDIDATE_WATCHING, CANDIDATE_NOTIFIED,
                 candidate["candidate_id"], cutoff, ceiling),
            )
            siblings = [dict(r) for r in await cur.fetchall()]

        for other in siblings:
            a1, a2 = int(candidate.get("assignee_id") or 0), int(other.get("assignee_id") or 0)
            if a1 and a2 and a1 != a2:
                continue
            sim = _similarity(
                f"{candidate.get('title','')} {candidate.get('description','')}",
                f"{other.get('title','')} {other.get('description','')}",
            )
            same_assignee = bool(a1 and a2 and a1 == a2)
            same_related = bool(
                int(candidate.get("related_task_id") or 0)
                and int(other.get("related_task_id") or 0)
                and int(candidate.get("related_task_id") or 0) == int(other.get("related_task_id") or 0)
            )
            title_sim = _similarity(candidate.get("title", "") or "", other.get("title", "") or "")
            if not same_related and sim < 0.38 and not (same_assignee and title_sim >= 0.60):
                continue
            # Keep the older candidate as the conversation anchor.
            keep, absorb = (other, candidate) if int(other["created_ts"]) <= int(candidate["created_ts"]) else (candidate, other)
            await self._merge_candidate(keep,
                source_text=absorb.get("source_text", ""),
                context_text=absorb.get("context_text", ""),
                title=absorb.get("title", ""),
                description=absorb.get("description", ""),
                assignee_id=absorb.get("assignee_id", 0),
                deadline_ts=absorb.get("deadline_ts", 0),
                deadline_source=absorb.get("deadline_source", "missing"),
                category=absorb.get("category", ""),
                confidence=absorb.get("confidence", 0),
                related_task_id=absorb.get("related_task_id", 0),
            )
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE task_detect_candidates SET status=?, related_task_id=?, updated_ts=? WHERE candidate_id=?",
                    (CANDIDATE_DUPLICATE, int(keep["candidate_id"]), _now_ts(), int(absorb["candidate_id"])),
                )
                await db.commit()
            return int(absorb["candidate_id"]) == int(candidate["candidate_id"])
        return False

    @tasks.loop(minutes=1)
    async def candidate_watcher(self):
        if not self.channel_ids:
            return
        now = _now_ts()
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM task_detect_candidates WHERE status=? AND notify_after_ts<=? ORDER BY confidence DESC, created_ts ASC LIMIT 10",
                (CANDIDATE_WATCHING, now),
            )
            rows = [dict(r) for r in await cur.fetchall()]
        for candidate in rows:
            try:
                # v2: 同一段討論即使前面已經各自形成候選，也先在通知前合併，
                # 避免管理員一次收到 3~4 張幾乎相同的候選卡。
                if await self._consolidate_watching_candidate(candidate):
                    continue
                candidate = await self._candidate_by_id(candidate["candidate_id"]) or candidate

                # 通知前只用文字相似度提供「可能既有任務」提示，不再自動壓掉。
                # 是否為 follow-up 以 AI 的 candidate_type / related_task_id 語意判斷為優先。
                related_id, sim = await self._find_related_existing_task(
                    guild_id=candidate["guild_id"], title=candidate["title"], description=candidate["description"], assignee_id=candidate["assignee_id"]
                )
                if related_id and sim >= 0.42:
                    candidate["related_task_id"] = related_id
                    async with aiosqlite.connect(DB_PATH) as db:
                        await db.execute("UPDATE task_detect_candidates SET related_task_id=? WHERE candidate_id=?", (related_id, candidate["candidate_id"]))
                        await db.commit()
                await self._notify_candidate(candidate)
            except Exception:
                logging.exception("candidate watcher failed: %s", candidate.get("candidate_id"))

    @candidate_watcher.before_loop
    async def before_candidate_watcher(self):
        await self.bot.wait_until_ready()
        await self._init_tables()

    @taskdetect_group.command(name="status", description="查看任務自動偵測設定（管理員）")
    async def detect_status(self, interaction: discord.Interaction):
        if not interaction.guild or not await self._is_candidate_admin(interaction.user.id, interaction.guild.id):
            return await interaction.response.send_message("需要伺服器管理權限。", ephemeral=True)
        used_requests, used_chars = await self._ai_usage_today()
        remaining = max(0, self.ai_max_requests_per_day - used_requests)
        await interaction.response.send_message(
            "🤖 **任務自動偵測設定**\n"
            f"版本：`{TASK_DETECT_VERSION}`\n"
            f"監測頻道：{', '.join(f'<#{x}>' for x in sorted(self.channel_ids)) or '未設定（功能停用）'}\n"
            f"排除頻道：{', '.join(f'<#{x}>' for x in sorted(self.excluded_channel_ids)) or '無'}\n"
            f"候選任務管理頻道：{f'<#{self.admin_channel_id}>' if self.admin_channel_id else '未設定'}\n"
            f"重複／追蹤測試通知：{'開啟' if self.debug_duplicate_notify else '關閉'}\n"
            f"判定門檻：`{self.threshold}%`\n"
            f"前後文：最近 `{self.context_limit}` 則／`{self.context_minutes}` 分鐘\n"
            f"靜置確認：`{self.quiet_minutes}` 分鐘\n"
            f"Groq 語意判斷：`{'啟用' if self.ai_enabled and self.ai_api_key else '未啟用／缺少 GROQ_API_KEY'}`\n"
            f"Groq 模型：`{self.ai_model}`｜對話合併等待：`{self.ai_debounce_seconds}` 秒\n"
            f"本機免費保護：今天 AI 請求嘗試 `{used_requests}/{self.ai_max_requests_per_day}` 次，剩餘 `{remaining}` 次；送出文字約 `{used_chars}` 字\n"
            f"AI 前置篩選門檻：`{self.ai_prefilter_threshold}`（普通聊天低於此分不送 Groq；強訊號可直接通過）\n"
            f"自我校正權重：`{', '.join(f'{k}:{v:+d}' for k,v in sorted(self._adaptive_weights.items())) or '尚未學習'}`\n"
            f"跨時段待承接議題：保留 `{self.open_topic_hours}` 小時（Reply / Reaction / 晚回覆可接回）\n"
            f"單次限制：最多 `{self.ai_max_context_messages}` 則／`{self.ai_max_input_chars}` 字；最短請求間隔 `{self.ai_min_request_interval}` 秒\n"
            f"Groq 最大輸出：`{self.ai_max_output_tokens}` completion tokens｜reasoning=`low`｜strict JSON Schema\n"
            "模式：本機輕量前置篩選 → Groq 語意判斷 → 直接交辦/自我規劃可成候選；詢問式交辦可等待承接；認知落差交管理員確認 → 既有任務比對 → 候選任務。",
            ephemeral=True,
        )

    @taskdetect_group.command(name="inbox", description="查看尚待處理的候選任務（管理員）")
    async def detect_inbox(self, interaction: discord.Interaction):
        if not interaction.guild or not await self._is_candidate_admin(interaction.user.id, interaction.guild.id):
            return await interaction.response.send_message("需要伺服器管理權限。", ephemeral=True)
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT candidate_id, title, confidence, status, assignee_id, deadline_ts, related_task_id FROM task_detect_candidates WHERE guild_id=? AND status IN (?, ?) ORDER BY created_ts DESC LIMIT 20",
                (interaction.guild.id, CANDIDATE_WATCHING, CANDIDATE_NOTIFIED),
            )
            rows = await cur.fetchall()
        if not rows:
            return await interaction.response.send_message("目前沒有待處理候選任務。", ephemeral=True)
        lines = ["📥 **候選任務 Inbox**"]
        for r in rows:
            assignee_text = f"<@{r['assignee_id']}>" if r["assignee_id"] else "未指定"
            lines.append(
                f"`#{r['candidate_id']}` {r['title']}｜{r['confidence']}%｜{r['status']}｜"
                f"{assignee_text}｜{_fmt_dt(r['deadline_ts'])}"
                + (f"｜可能與既有任務相關" if r['related_task_id'] else "")
            )
        await interaction.response.send_message("\n".join(lines)[:1900], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @taskdetect_group.command(name="history", description="查看最近偵測管線與處理紀錄（管理員）")
    @app_commands.describe(limit="顯示幾筆，最多 30")
    async def detect_history(self, interaction: discord.Interaction, limit: int = 15):
        if not interaction.guild or not await self._is_candidate_admin(interaction.user.id, interaction.guild.id):
            return await interaction.response.send_message("需要伺服器管理權限。", ephemeral=True)
        limit = max(1, min(30, int(limit)))
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM task_detect_pipeline_logs WHERE guild_id=? ORDER BY id DESC LIMIT ?",
                (interaction.guild.id, limit),
            )
            rows = await cur.fetchall()
        if not rows:
            return await interaction.response.send_message("目前沒有偵測管線紀錄。", ephemeral=True)
        lines = ["🧭 **任務偵測管線紀錄**"]
        for r in rows:
            ai_text = "未送 AI" if not r["sent_ai"] else f"AI:{r['ai_candidate_type'] or '-'} / {r['ai_assignment_mode'] or '-'} / {r['ai_confidence']}%"
            lines.append(
                f"`{_fmt_dt(r['created_ts'])}`｜<#{r['channel_id']}>｜訊息 `{r['message_id']}`\n"
                f"階段：`{r['stage']}`｜前置 `{r['prefilter_score']}`｜{ai_text}\n"
                f"訊號：{_clip(r['prefilter_reasons'] or '無', 220)}\n"
                f"結果：`{r['outcome'] or '-'}`｜{_clip(r['detail'] or '', 260)}"
            )
        await interaction.response.send_message("\n\n".join(lines)[:1900], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


    @taskdetect_group.command(name="learning", description="查看任務偵測的本地學習紀錄與權重（管理員）")
    async def detect_learning(self, interaction: discord.Interaction):
        if not interaction.guild or not await self._is_candidate_admin(interaction.user.id, interaction.guild.id):
            return await interaction.response.send_message("需要伺服器管理權限。", ephemeral=True)

        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                """
                SELECT trigger_key, weight, positive_count, negative_count, updated_ts
                FROM task_detect_trigger_learning
                ORDER BY ABS(weight) DESC, updated_ts DESC
                LIMIT 12
                """
            )
            weights = await cur.fetchall()
            cur = await db.execute(
                """
                SELECT source_text, label, source, corrected_by, final_task_text, created_ts
                FROM task_detect_learning_samples
                WHERE guild_id=?
                ORDER BY id DESC
                LIMIT 8
                """,
                (interaction.guild.id,),
            )
            samples = await cur.fetchall()

        lines = ["🧠 **任務偵測學習狀態**"]
        if weights:
            lines.append("**觸發權重**")
            for r in weights:
                lines.append(
                    f"`{r['trigger_key']}`：{int(r['weight']):+d}｜正 {r['positive_count']}｜負 {r['negative_count']}"
                )
        else:
            lines.append("**觸發權重**：尚未累積。")

        if samples:
            lines.append("\n**最近人工／強制分析樣本**")
            for r in samples:
                label_map = {
                    "task_candidate": "✅ 應形成候選",
                    "not_task": "❌ 非任務",
                    "formal_task": "📌 正式任務內容",
                    "task_edit_preference": "✏️ 任務修改偏好",
                    "candidate_correction": "🧭 管理員判斷修正",
                }
                label = label_map.get(r["label"], r["label"])
                summary = _clip(r["source_text"] or r["final_task_text"] or "", 90)
                lines.append(f"{label}｜`{_fmt_dt(r['created_ts'])}`｜{summary}")
                if r["final_task_text"]:
                    lines.append(f"　↳ 最終採用：{_clip(r['final_task_text'], 130)}")
        else:
            lines.append("\n**人工樣本**：尚未紀錄。")

        lines.append("\n這些紀錄儲存在 Bot 的 SQLite；Groq 本身不會永久記住你的對話。後續分析會把近期人工樣本附帶給 Groq 作為本伺服器的判斷參考。")
        await interaction.response.send_message(
            "\n".join(lines)[:1900],
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @taskdetect_group.command(name="analyze", description="強制分析訊息；可手動指定多個前後文連結")
    @app_commands.describe(
        message_link="主要訊息連結",
        context_links="可貼多個相關訊息連結，以空白、逗號或換行分隔（可留空）",
        include_between="若手動連結都在同一頻道，是否自動把最早到最晚之間的訊息一起納入",
    )
    async def detect_analyze(
        self,
        interaction: discord.Interaction,
        message_link: str,
        context_links: str = "",
        include_between: bool = True,
    ):
        if not interaction.guild or not await self._is_candidate_admin(interaction.user.id, interaction.guild.id):
            return await interaction.response.send_message("需要伺服器管理權限。", ephemeral=True)

        links = self._extract_discord_message_links(message_link)
        if not links:
            return await interaction.response.send_message("主要訊息連結格式不正確。", ephemeral=True)
        guild_id, channel_id, message_id = links[0]
        if guild_id != interaction.guild.id:
            return await interaction.response.send_message("只能分析目前伺服器內的訊息。", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        channel = interaction.guild.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except Exception as exc:
                return await interaction.followup.send(f"找不到該頻道：{exc}", ephemeral=True)
        try:
            target = await channel.fetch_message(message_id)
        except Exception as exc:
            return await interaction.followup.send(f"讀取主要訊息失敗：{exc}", ephemeral=True)
        if target.author.bot:
            return await interaction.followup.send("不分析 Bot 訊息。", ephemeral=True)

        context_messages, context_mode = await self._load_explicit_context_messages(
            guild=interaction.guild,
            primary_channel=channel,
            target=target,
            context_links=context_links,
            include_between=include_between,
        )

        self.contexts[channel_id].clear()
        for msg in context_messages:
            if int(msg.channel.id) == int(channel_id):
                self._record_context_message(msg)

        self._cross_time_hints[int(channel_id)] = await self._build_cross_time_hint(target)

        # 強制分析可重複檢查舊訊息；若該來源以前已處理過，先記住舊狀態。
        previous_candidate = await self._candidate_by_source(target.id)
        previous_status = previous_candidate.get("status") if previous_candidate else ""
        await self._analyze_message(target, force_ai=True, learning_source="force_preview_only")
        candidate = await self._candidate_by_source(target.id)

        range_text = (
            f"**分析範圍**：{context_mode}｜共 {len(context_messages)} 則"
            if context_messages else
            f"**分析範圍**：{context_mode}"
        )

        if candidate and candidate.get("status") in {CANDIDATE_WATCHING, CANDIDATE_NOTIFIED}:
            if candidate.get("status") == CANDIDATE_WATCHING:
                await self._notify_candidate(candidate)
            await self._learn_from_analysis(
                message=target,
                analysis={"is_task_candidate": True, "candidate_type": "new_task"},
                source=f"force_confirmed_candidate_{interaction.user.id}",
            )
            await self._record_learning_sample(
                guild_id=guild_id,
                message_id=message_id,
                source_text=self._context_text(self._context_for_channel(channel_id)),
                label="task_candidate",
                source="force_auto_candidate",
                corrected_by=interaction.user.id,
                metadata={"context_mode": context_mode, "context_count": len(context_messages)},
            )
            return await interaction.followup.send(
                f"🧪 **強制分析結果**：已形成候選\n"
                f"{range_text}\n"
                f"**任務**：{candidate['title']}\n"
                "候選已送到管理頻道；若判斷錯誤，可在候選卡按「判斷錯誤」。",
                ephemeral=True,
            )

        prior_line = (
            f"\n**先前處理狀態**：`{previous_status}`；若你仍按「其實應該形成候選」，V14 會重新開啟同一來源候選。"
            if previous_status and previous_status not in {CANDIDATE_WATCHING, CANDIDATE_NOTIFIED}
            else ""
        )
        await interaction.followup.send(
            f"🧪 **強制分析結果**：目前沒有形成候選。\n"
            f"{range_text}{prior_line}\n"
            "這次結果尚未作為負樣本學習。\n"
            "如果這整段其實是同一件工作，請按「其實應該形成候選」。",
            view=ForceMissReviewView(self, guild_id, channel_id, message_id),
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(TaskDetect(bot))
