import asyncio
import logging
from datetime import datetime

from aiogram import Bot

log = logging.getLogger("anonbot")
# подбор пары должен идти строго по одному
match_lock = asyncio.Lock()


def when(ts: int) -> str:
    if ts == -1:
        return "навсегда"
    return datetime.fromtimestamp(ts).strftime("%d.%m %H:%M") if ts else "—"


async def safe_send(bot: Bot, chat_id: int, text: str, **kwargs) -> bool:
    try:
        for i in range(0, len(text), 4000):
            await bot.send_message(chat_id, text[i:i + 4000], **kwargs)
        return True
    except Exception as e:
        log.warning("send to %s failed: %s", chat_id, e)
        return False


async def send_media(bot: Bot, chat_id: int, kind: str, file_id: str, caption: str = ""):
    """Отправка сохранённого файла по file_id (для просмотра админом)."""
    method = getattr(bot, f"send_{kind}")
    if kind in ("video_note", "sticker"):
        if caption:
            await bot.send_message(chat_id, caption)
        await method(chat_id, file_id)
    else:
        await method(chat_id, file_id, caption=caption[:1024] or None)
