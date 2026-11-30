# Submission source-review copy; upstream production files were not edited.
import logging
import os
from datetime import datetime, timedelta, timezone

import discord

DM_REPORT_CHANNEL_ID = int(os.getenv("DM_REPORT_CHANNEL_ID") or "0")


def _clip(value: str, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


async def send_audited_dm(bot, user, content: str | None = None, *, source: str = "unknown", audit_content: str | None = None, **send_kwargs):
    """Send any DM payload and report its content and result to the private management channel."""
    body = str(content or "")
    if audit_content is None:
        audit_content = body or "（無文字內容）"
    target_id = int(getattr(user, "id", 0) or 0)
    sent = False
    error_text = ""
    message_id = 0
    try:
        if content is not None and not send_kwargs:
            message = await user.send(content)
        else:
            if content is not None:
                send_kwargs["content"] = content
            message = await user.send(**send_kwargs)
        sent = True
        message_id = int(getattr(message, "id", 0) or 0)
        return message
    except Exception as exc:
        error_text = _clip(str(exc), 500)
        logging.exception("audited DM failed user=%s source=%s", target_id, source)
        raise
    finally:
        await _report_dm(
            bot,
            user_id=target_id,
            direction="outgoing",
            source=source,
            content=audit_content,
            success=sent,
            error_message=error_text,
            message_id=message_id,
        )


async def send_audited_dm_stickers(bot, user, stickers, *, source: str = "unknown"):
    sticker_list = list(stickers or [])
    description = "、".join(
        f"{getattr(sticker, 'name', '未命名')} (`{int(getattr(sticker, 'id', 0) or 0)}`)"
        for sticker in sticker_list
    ) or "（沒有貼圖）"
    return await send_audited_dm(
        bot,
        user,
        source=source,
        audit_content=f"貼圖：{description}",
        stickers=sticker_list,
    )


async def report_incoming_dm(bot, *, user_id: int, content: str, source: str, response: str = "", success: bool = True, error_message: str = ""):
    await _report_dm(
        bot,
        user_id=user_id,
        direction="incoming",
        source=source,
        content=content,
        response=response,
        success=success,
        error_message=error_message,
    )


async def _report_dm(bot, *, user_id: int, direction: str, source: str, content: str, response: str = "", success: bool, error_message: str = "", message_id: int = 0):
    try:
        get_channel = getattr(bot, "get_channel", None)
        if not callable(get_channel):
            return
        channel = get_channel(DM_REPORT_CHANNEL_ID)
        if channel is None:
            channel = await bot.fetch_channel(DM_REPORT_CHANNEL_ID)
        status = "成功" if success else "失敗"
        title = "📥 收到音蝠私訊" if direction == "incoming" else "📤 音蝠發送私訊"
        report = (
            f"{title}\n"
            f"使用者：<@{int(user_id)}> (`{int(user_id)}`)\n"
            f"時間：`{datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')}`\n"
            f"訊息 ID：`{int(message_id or 0)}`\n"
            f"來源：`{_clip(source, 120)}`\n"
            f"結果：`{status}`\n"
            f"內容：\n{_clip(content, 1200)}"
        )
        if response:
            report += f"\n回覆：\n{_clip(response, 1000)}"
        if error_message:
            report += f"\n錯誤：`{_clip(error_message, 500)}`"
        await channel.send(report)
    except Exception:
        logging.exception("failed to report DM activity channel=%s", DM_REPORT_CHANNEL_ID)
