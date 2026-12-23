import asyncio

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

import config
from common import log, match_lock, safe_send, send_media, when
from db import FOREVER, db, now

router = Router()
# не-админы сюда не попадают вообще
router.message.filter(F.from_user.id.in_(config.ADMIN_IDS), F.chat.type == "private")

HELP = """🛠 Админка

Люди
/users [стр] — список
/find текст — поиск по нику, имени, id
/user id — карточка
/ban id [часы] [причина] — без часов навсегда
/unban id
/banlist
/kick id — разорвать диалог
/say id текст — написать от бота
/broadcast текст — всем

Переписка
/chats — активные диалоги
/dialogs [id] — последние диалоги (всех или человека)
/dialog номер — переписка
/export номер — переписка файлом
/msgs id [сколько] — что писал человек
/search текст — поиск по сообщениям
/media номер — открыть фото/голосовое
/watch id — читать человека вживую
/watch all — читать всех вживую
/unwatch id|all|off

Жалобы
/reports
/done номер

Деньги
/payments
/grant id [дней] — доступ к медиа бесплатно
/revoke id
/refund номер — вернуть звёзды

Прочее
/stats
/set — настройки
/purge дней — удалить сообщения старше N дней"""


def number(command: CommandObject, index: int = 0, default=None):
    parts = (command.args or "").split()
    try:
        return int(parts[index])
    except (IndexError, ValueError):
        return default


async def reply(message: Message, lines, empty="Пусто."):
    await safe_send(message.bot, message.chat.id, "\n".join(lines) or empty)


def line(m: dict) -> str:
    media = "" if m["kind"] == "text" else f"[{m['kind']} /media {m['id']}] "
    return f"{when(m['ts'])} d{m['dialog_id']} {m['from_id']}: {media}{m['body']}"


@router.message(Command("admin"))
async def admin_help(message: Message):
    await message.answer(HELP)


@router.message(Command("stats"))
async def stats(message: Message):
    day = now() - 86400
    q = db.count
    await reply(message, [
        f"👥 Пользователей: {await q('SELECT COUNT(*) FROM anon_users')}",
        f"Активных за сутки: {await q('SELECT COUNT(*) FROM anon_users WHERE last_seen > ?', day)}",
        f"💬 Диалогов сейчас: {await q('SELECT COUNT(*) FROM anon_pairs') // 2}",
        f"В очереди: {await q('SELECT COUNT(*) FROM anon_queue')}",
        f"Сообщений за сутки: {await q('SELECT COUNT(*) FROM anon_messages WHERE ts > ?', day)}",
        f"Забанено: {await q('SELECT COUNT(*) FROM anon_users WHERE banned_until = -1 OR banned_until > ?', now())}",
        f"Открытых жалоб: {await q('SELECT COUNT(*) FROM anon_reports WHERE done = 0')}",
        f"⭐ Получено: {await q('SELECT SUM(amount) FROM anon_payments WHERE refunded = 0')}",
    ])


@router.message(Command("users"))
async def users(message: Message, command: CommandObject):
    page = max(number(command, default=1), 1)
    rows = await db.all("SELECT * FROM anon_users ORDER BY last_seen DESC LIMIT 30 OFFSET ?", (page - 1) * 30)
    await reply(message, [f"{u['user_id']} @{u['username'] or '—'} {u['first_name'] or ''} · {when(u['last_seen'])}"
                          for u in rows])


@router.message(Command("find"))
async def find(message: Message, command: CommandObject):
    text = (command.args or "").lstrip("@")
    if not text:
        await message.answer("/find текст")
        return
    like = f"%{text}%"
    rows = await db.all(
        "SELECT * FROM anon_users WHERE lower(username) LIKE lower(?) OR lower(first_name) LIKE lower(?) "
        "OR CAST(user_id AS TEXT) LIKE ? LIMIT 30", like, like, like)
    await reply(message, [f"/user {u['user_id']} @{u['username'] or '—'} {u['first_name'] or ''}" for u in rows])


@router.message(Command("user"))
async def card(message: Message, command: CommandObject):
    uid = number(command)
    u = await db.user(uid) if uid else None
    if not u:
        await message.answer("Не найден. /user id")
        return
    pair = await db.pair(uid)
    banned = f"да, до {when(u['banned_until'])} ({u['ban_reason']})" if await db.is_banned(uid) else "нет"
    await reply(message, [
        f"👤 {uid} @{u['username'] or '—'} {u['first_name'] or ''}",
        f"Пришёл: {when(u['created'])}, был: {when(u['last_seen'])}",
        f"Бан: {banned}",
        f"Медиа: {when(u['media_until']) if await db.has_media(uid) else 'нет'}",
        f"Сообщений: {await db.count('SELECT COUNT(*) FROM anon_messages WHERE from_id = ?', uid)}",
        f"Жалоб на него: {await db.count('SELECT COUNT(*) FROM anon_reports WHERE reported = ?', uid)}",
        f"Сейчас говорит с: {pair['partner_id'] if pair else '—'}",
        f"\n/msgs {uid}\n/dialogs {uid}\n/watch {uid}\n/ban {uid}\n/unban {uid}\n/kick {uid}\n/grant {uid}",
    ])


async def disconnect(bot: Bot, uid: int):
    async with match_lock:
        partner = await db.leave(uid)
    if partner:
        await safe_send(bot, partner, "🔴 The chat was ended by a moderator. /next")
    return partner


@router.message(Command("ban"))
async def ban(message: Message, command: CommandObject, bot: Bot):
    uid = number(command)
    if not uid:
        await message.answer("/ban id [часы] [причина]")
        return
    if uid in config.ADMIN_IDS:
        await message.answer("Админа забанить нельзя.")
        return
    rest = (command.args or "").split()[1:]
    hours = int(rest.pop(0)) if rest and rest[0].isdecimal() else 0
    until = now() + hours * 3600 if hours else FOREVER
    await db.ban(uid, until, " ".join(rest))
    await disconnect(bot, uid)
    await safe_send(bot, uid, "⛔ You have been blocked.")
    await message.answer(f"Забанен {uid} до: {when(until)}")


@router.message(Command("unban"))
async def unban(message: Message, command: CommandObject, bot: Bot):
    uid = number(command)
    if not uid:
        await message.answer("/unban id")
        return
    await db.ban(uid, 0)
    await safe_send(bot, uid, "✅ You have been unblocked.")
    await message.answer(f"Разбанен {uid}")


@router.message(Command("banlist"))
async def banlist(message: Message):
    rows = await db.all("SELECT * FROM anon_users WHERE banned_until = -1 OR banned_until > ? LIMIT 100", now())
    await reply(message, [f"{u['user_id']} @{u['username'] or '—'} до {when(u['banned_until'])} {u['ban_reason']}"
                          for u in rows])


@router.message(Command("kick"))
async def kick(message: Message, command: CommandObject, bot: Bot):
    uid = number(command)
    if not uid:
        await message.answer("/kick id")
        return
    partner = await disconnect(bot, uid)
    await safe_send(bot, uid, "🔴 The chat was ended by a moderator. /next")
    await message.answer("Диалог разорван." if partner else "Он не в диалоге (из очереди убран).")


@router.message(Command("say"))
async def say(message: Message, command: CommandObject, bot: Bot):
    uid = number(command)
    parts = (command.args or "").split(maxsplit=1)
    if not uid or len(parts) < 2:
        await message.answer("/say id текст")
        return
    ok = await safe_send(bot, uid, f"📩 Admin: {parts[1]}")
    await message.answer("Отправлено." if ok else "Не доставлено.")


@router.message(Command("broadcast"))
async def broadcast(message: Message, command: CommandObject, bot: Bot):
    if not command.args:
        await message.answer("/broadcast текст")
        return
    rows = await db.all("SELECT user_id FROM anon_users WHERE banned_until != -1 AND banned_until <= ?", now())
    await message.answer(f"Рассылаю {len(rows)} пользователям...")
    sent = 0
    for r in rows:
        sent += await safe_send(bot, r["user_id"], command.args)
        await asyncio.sleep(0.05)  # лимит Telegram
    await message.answer(f"Готово: {sent}/{len(rows)}")


@router.message(Command("chats"))
async def chats(message: Message):
    rows = await db.all("SELECT * FROM anon_dialogs WHERE ended = 0 ORDER BY id DESC LIMIT 50")
    await reply(message, [f"/dialog {d['id']} · {d['user1']} ↔ {d['user2']} с {when(d['started'])}" for d in rows])


@router.message(Command("dialogs"))
async def dialogs(message: Message, command: CommandObject):
    uid = number(command)
    if uid:
        rows = await db.all("SELECT * FROM anon_dialogs WHERE user1 = ? OR user2 = ? ORDER BY id DESC LIMIT 30",
                            uid, uid)
    else:
        rows = await db.all("SELECT * FROM anon_dialogs ORDER BY id DESC LIMIT 30")
    await reply(message, [f"/dialog {d['id']} · {d['user1']} ↔ {d['user2']} {when(d['started'])}" for d in rows])


@router.message(Command("dialog"))
async def dialog(message: Message, command: CommandObject):
    did = number(command)
    if not did:
        await message.answer("/dialog номер")
        return
    rows = await db.all("SELECT * FROM anon_messages WHERE dialog_id = ? ORDER BY id DESC LIMIT 100", did)
    await reply(message, [line(m) for m in reversed(rows)])


@router.message(Command("export"))
async def export(message: Message, command: CommandObject, bot: Bot):
    did = number(command)
    rows = await db.all("SELECT * FROM anon_messages WHERE dialog_id = ? ORDER BY id", did) if did else []
    if not rows:
        await message.answer("Пусто. /export номер")
        return
    data = "\n".join(line(m) for m in rows).encode("utf-8")
    await bot.send_document(message.chat.id, BufferedInputFile(data, filename=f"dialog_{did}.txt"))


@router.message(Command("msgs"))
async def msgs(message: Message, command: CommandObject):
    uid = number(command)
    if not uid:
        await message.answer("/msgs id [сколько]")
        return
    limit = min(max(number(command, 1, 30), 1), 200)
    rows = await db.all("SELECT * FROM anon_messages WHERE from_id = ? ORDER BY id DESC LIMIT ?", uid, limit)
    await reply(message, [line(m) for m in reversed(rows)])


@router.message(Command("search"))
async def search(message: Message, command: CommandObject):
    if not command.args:
        await message.answer("/search текст")
        return
    rows = await db.all("SELECT * FROM anon_messages WHERE lower(body) LIKE lower(?) ORDER BY id DESC LIMIT 50",
                        f"%{command.args}%")
    await reply(message, [line(m) for m in reversed(rows)])


@router.message(Command("media"))
async def media(message: Message, command: CommandObject, bot: Bot):
    m = await db.one("SELECT * FROM anon_messages WHERE id = ?", number(command, default=0))
    if not m or not m["file_id"]:
        await message.answer("Медиа с таким номером нет.")
        return
    try:
        await send_media(bot, message.chat.id, m["kind"], m["file_id"], line(m))
    except Exception as e:
        log.warning("media %s: %s", m["id"], e)
        await message.answer("Telegram не отдал файл.")


@router.message(Command("watch"))
async def watch(message: Message, command: CommandObject):
    target = 0 if (command.args or "").strip() == "all" else number(command)
    if target is None:
        rows = await db.all("SELECT target_id FROM anon_watch WHERE admin_id = ?", message.from_user.id)
        await reply(message, ["Слежу за: " + ", ".join(str(r["target_id"] or "всеми") for r in rows)] if rows else [],
                    "/watch id или /watch all")
        return
    await db.run("INSERT INTO anon_watch (admin_id, target_id) VALUES (?, ?) "
                 "ON CONFLICT (admin_id, target_id) DO NOTHING", message.from_user.id, target)
    await message.answer("👁 Включено. Отключить: /unwatch off")


@router.message(Command("unwatch"))
async def unwatch(message: Message, command: CommandObject):
    arg = (command.args or "").strip()
    if arg == "off":
        await db.run("DELETE FROM anon_watch WHERE admin_id = ?", message.from_user.id)
    else:
        target = 0 if arg == "all" else number(command)
        if target is None:
            await message.answer("/unwatch id|all|off")
            return
        await db.run("DELETE FROM anon_watch WHERE admin_id = ? AND target_id = ?", message.from_user.id, target)
    await message.answer("Отключено.")


@router.message(Command("reports"))
async def reports(message: Message):
    rows = await db.all("SELECT * FROM anon_reports WHERE done = 0 ORDER BY id DESC LIMIT 30")
    await reply(message, [f"#{r['id']} {r['reporter']} → {r['reported']}: {r['reason']}\n"
                          f"/dialog {r['dialog_id']}  /ban {r['reported']}  /done {r['id']}" for r in rows])


@router.message(Command("done"))
async def done(message: Message, command: CommandObject):
    rid = number(command)
    if not rid:
        await message.answer("/done номер")
        return
    await db.run("UPDATE anon_reports SET done = 1 WHERE id = ?", rid)
    await message.answer("Закрыта.")


@router.message(Command("payments"))
async def payments(message: Message):
    rows = await db.all("SELECT * FROM anon_payments ORDER BY id DESC LIMIT 30")
    await reply(message, [f"#{p['id']} {p['user_id']} {p['amount']}⭐ {when(p['ts'])}"
                          + (" (возврат)" if p["refunded"] else f"  /refund {p['id']}") for p in rows])


@router.message(Command("grant"))
async def grant(message: Message, command: CommandObject):
    uid, days = number(command), number(command, 1, 0)
    if not uid or not await db.user(uid):
        await message.answer("/grant id [дней] — человек должен хоть раз написать боту")
        return
    await db.set_media(uid, now() + days * 86400 if days > 0 else FOREVER)
    await message.answer("Доступ выдан.")


@router.message(Command("revoke"))
async def revoke(message: Message, command: CommandObject):
    uid = number(command)
    if not uid:
        await message.answer("/revoke id")
        return
    await db.set_media(uid, 0)
    await message.answer("Доступ снят.")


@router.message(Command("refund"))
async def refund(message: Message, command: CommandObject, bot: Bot):
    p = await db.one("SELECT * FROM anon_payments WHERE id = ?", number(command, default=0))
    if not p or p["refunded"]:
        await message.answer("Нет такого платежа или уже возвращён.")
        return
    try:
        await bot.refund_star_payment(user_id=p["user_id"], telegram_payment_charge_id=p["charge_id"])
    except Exception as e:
        await message.answer(f"Не получилось: {e}")
        return
    await db.run("UPDATE anon_payments SET refunded = 1 WHERE id = ?", p["id"])
    await db.set_media(p["user_id"], 0)
    await message.answer("Звёзды возвращены, доступ снят.")


@router.message(Command("set"))
async def settings(message: Message, command: CommandObject):
    parts = (command.args or "").split()
    keys = ("price", "media_days", "limit", "channel")
    if len(parts) == 2 and parts[0] in keys:
        key, value = parts
        valid = (value == "-" or value.startswith("@")) if key == "channel" else value.isdecimal()
        if key == "price":
            valid = valid and 1 <= int(value) <= 10000
        if valid:
            await db.set_setting(key, value)
            await message.answer("Сохранено.")
            return
    await reply(message, [f"{k} = {await db.setting(k)}" for k in keys]
                + ["", "/set price 100", "/set media_days 30 (0 = навсегда)",
                   "/set limit 5 (0 = без лимита)", "/set channel @name (- = выключить)"])


@router.message(Command("purge"))
async def purge(message: Message, command: CommandObject):
    days = number(command)
    if days is None or days < 1:
        await message.answer("/purge дней (минимум 1)")
        return
    await db.run("DELETE FROM anon_messages WHERE ts < ?", now() - days * 86400)
    await message.answer("Удалено.")
