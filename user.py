from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramForbiddenError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import LabeledPrice, Message, PreCheckoutQuery

import config
import texts
from common import log, match_lock, safe_send, send_media
from db import FOREVER, db, now

router = Router()
router.message.filter(F.chat.type == "private")

# всё перечисленное платное
MEDIA = ("photo", "video_note", "voice", "video", "animation", "audio", "document", "sticker")


async def allowed(message: Message) -> bool:
    u = message.from_user
    await db.touch(u.id, u.username, u.first_name)
    if await db.is_banned(u.id):
        await message.answer(texts.BANNED)
        return False
    return True


@router.message(CommandStart())
async def start(message: Message, bot: Bot):
    u = message.from_user
    is_new = not await db.user(u.id)
    if not await allowed(message):
        return
    if is_new:
        for admin in config.ADMIN_IDS:
            await safe_send(bot, admin, f"🆕 Новый пользователь: {u.id} @{u.username or '—'}")
    await message.answer(texts.WELCOME)


@router.message(Command("commands", "help"))
async def help_cmd(message: Message):
    await message.answer(texts.WELCOME)


@router.message(Command("terms"))
async def terms(message: Message):
    await message.answer(texts.TERMS)


@router.message(Command("paysupport"))
async def paysupport(message: Message, command: CommandObject, bot: Bot):
    if not command.args:
        await message.answer(texts.PAYSUPPORT)
        return
    if await db.cooldown(message.from_user.id, "paysupport", 60):
        await message.answer(texts.SLOW_DOWN)
        return
    for admin in config.ADMIN_IDS:
        await safe_send(bot, admin, f"💳 Вопрос по оплате от {message.from_user.id}:\n{command.args}\n"
                                    f"Ответить: /say {message.from_user.id} текст")
    await message.answer("✅ Sent.")


async def is_subscribed(bot: Bot, channel: str, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(channel, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception as e:
        # бот должен быть админом канала, иначе проверка не работает
        log.warning("subscription check failed: %s", e)
        return False


@router.message(Command("next"))
async def next_partner(message: Message, bot: Bot):
    if not await allowed(message):
        return
    uid = message.from_user.id
    if await db.cooldown(uid, "next", 3):
        await message.answer(texts.SLOW_DOWN)
        return

    limit = int(await db.setting("limit"))
    if limit:
        u = await db.user(uid)
        used, reset_at = u["searches"], u["reset_at"]
        if now() > reset_at:
            used, reset_at = 0, now() + 3600
        if used >= limit:
            channel = await db.setting("channel")
            if channel == "-":
                await message.answer(texts.LIMIT.format(limit=limit))
                return
            if not await is_subscribed(bot, channel, uid):
                await message.answer(texts.LIMIT.format(limit=limit) + texts.SUBSCRIBE.format(channel=channel))
                return
        await db.run("UPDATE anon_users SET searches = ?, reset_at = ? WHERE user_id = ?", used + 1, reset_at, uid)

    async with match_lock:
        old = await db.leave(uid)
        partner = await db.match(uid)
    if old:
        await safe_send(bot, old, texts.PARTNER_LEFT)
    if partner:
        if await safe_send(bot, partner, texts.FOUND):
            await message.answer(texts.FOUND)
        else:  # собеседник заблокировал бота: выкидываем его и ищем дальше
            async with match_lock:
                await db.leave(partner)
                await db.match(uid)
            await message.answer(texts.WAITING)
    else:
        await message.answer(texts.WAITING)


@router.message(Command("stop"))
async def stop(message: Message, bot: Bot):
    async with match_lock:
        partner = await db.leave(message.from_user.id)
    if partner:
        await safe_send(bot, partner, texts.PARTNER_LEFT)
    await message.answer(texts.YOU_LEFT)


@router.message(Command("report"))
async def report(message: Message, command: CommandObject, bot: Bot):
    if not await allowed(message):
        return
    uid = message.from_user.id
    # берём последний диалог: можно пожаловаться, даже если собеседник уже вышел
    dialog = await db.last_dialog(uid)
    if not dialog:
        await message.answer(texts.NOTHING_TO_REPORT)
        return
    if await db.cooldown(uid, "report", 30):
        await message.answer(texts.SLOW_DOWN)
        return
    bad = dialog["user2"] if dialog["user1"] == uid else dialog["user1"]
    reason = (command.args or "без причины")[:500]
    await db.run("INSERT INTO anon_reports (reporter, reported, dialog_id, reason, ts) VALUES (?, ?, ?, ?, ?)",
                 uid, bad, dialog["id"], reason, now())
    for admin in config.ADMIN_IDS:
        await safe_send(bot, admin, f"📣 Жалоба: {uid} на {bad}\nПричина: {reason}\n"
                                    f"/dialog {dialog['id']}\n/user {bad}\n/ban {bad}")
    await message.answer(texts.REPORTED)


# ---------- оплата ----------
async def offer(message: Message, bot: Bot):
    price = int(await db.setting("price"))
    days = int(await db.setting("media_days"))
    period = f"{days} days" if days else "forever"
    await message.answer(texts.NEED_PAYMENT.format(price=price, period=period))
    await bot.send_invoice(
        message.chat.id,
        title="Media access",
        description=f"Send photos, video messages and voice ({period})",
        payload=f"media:{message.from_user.id}",
        currency="XTR",
        provider_token="",
        prices=[LabeledPrice(label="Media access", amount=price)],
    )


@router.message(Command("premium"))
async def premium(message: Message, bot: Bot):
    if not await allowed(message):
        return
    if await db.has_media(message.from_user.id):
        await message.answer(texts.ALREADY)
        return
    await offer(message, bot)


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery):
    uid = query.from_user.id
    error = None
    if query.invoice_payload != f"media:{uid}" or query.currency != "XTR":
        error = "Invalid invoice. Use /premium."
    elif query.total_amount != int(await db.setting("price")):
        error = "The price has changed. Use /premium."
    elif await db.is_banned(uid):
        error = "You are blocked."
    elif await db.has_media(uid):
        error = "Media is already unlocked."
    await query.answer(ok=error is None, error_message=error)


@router.message(F.successful_payment)
async def paid(message: Message, bot: Bot):
    pay = message.successful_payment
    u = message.from_user
    await db.touch(u.id, u.username, u.first_name)
    await db.run("INSERT INTO anon_payments (user_id, amount, charge_id, ts) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT (charge_id) DO NOTHING",
                 u.id, pay.total_amount, pay.telegram_payment_charge_id, now())
    days = int(await db.setting("media_days"))
    await db.set_media(u.id, now() + days * 86400 if days else FOREVER)
    await message.answer(texts.PAID)
    for admin in config.ADMIN_IDS:
        await safe_send(bot, admin, f"⭐ Оплата {pay.total_amount} от {u.id} @{u.username or '—'}")


# ---------- пересылка ----------
@router.message()
async def relay(message: Message, bot: Bot):
    if not await allowed(message):
        return
    uid = message.from_user.id
    if message.text and message.text.startswith("/"):
        await message.answer(texts.WELCOME)
        return
    kind = "text" if message.text else next((k for k in MEDIA if getattr(message, k, None)), None)
    if kind is None:  # контакты, геолокация, опросы и прочее раскрывают личность
        await message.answer(texts.UNSUPPORTED)
        return
    pair = await db.pair(uid)
    if not pair:
        await message.answer(texts.NOT_IN_CHAT)
        return
    if kind != "text" and not await db.has_media(uid):
        await offer(message, bot)
        return

    file_id = ""
    if kind == "photo":
        file_id = message.photo[-1].file_id
    elif kind != "text":
        file_id = getattr(message, kind).file_id
    body = message.text or message.caption or ""
    partner = pair["partner_id"]
    msg_id = await db.log(pair["dialog_id"], uid, partner, kind, body, file_id)

    try:
        # copy_message не показывает отправителя
        await bot.copy_message(partner, message.chat.id, message.message_id)
    except Exception as e:
        log.warning("relay to %s failed: %s", partner, e)
        await message.answer(texts.FAILED)
        if isinstance(e, TelegramForbiddenError):
            async with match_lock:
                await db.leave(uid)
            await message.answer(texts.PARTNER_LEFT)

    for admin in await db.watchers(uid, partner):
        head = f"👁 #{msg_id} d{pair['dialog_id']} {uid} → {partner}"
        try:
            if kind == "text":
                await safe_send(bot, admin, f"{head}\n{body}")
            else:
                await send_media(bot, admin, kind, file_id, f"{head}\n{body}")
        except Exception as e:
            log.warning("watch copy failed: %s", e)
