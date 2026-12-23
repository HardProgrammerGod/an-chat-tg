import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand
from aiohttp import web

import admin
import config
import user
from db import db


async def health(_):
    return web.Response(text="OK")


async def main():
    logging.basicConfig(level=logging.INFO)
    if not config.BOT_TOKEN or not config.ADMIN_IDS:
        raise SystemExit("Заполните BOT_TOKEN и ADMIN_IDS в .env")
    await db.connect()

    bot = Bot(token=config.BOT_TOKEN)
    dp = Dispatcher(disable_fsm=True)  # ничего не держим в памяти
    dp.include_routers(admin.router, user.router)

    # для хостингов, которым нужен открытый порт (Render и т.п.)
    app = web.Application()
    app.add_routes([web.get("/", health)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", config.PORT).start()

    await bot.set_my_commands([BotCommand(command=c, description=d) for c, d in [
        ("next", "Find a partner"), ("stop", "End the chat"), ("report", "Report partner"),
        ("premium", "Unlock media"), ("terms", "Rules"), ("paysupport", "Payment help")]])
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
