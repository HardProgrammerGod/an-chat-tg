import os

from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
# ADMIN_ID оставлен для совместимости со старым .env
ADMIN_IDS = [int(x) for x in (os.getenv("ADMIN_IDS") or os.getenv("ADMIN_ID") or "").split(",") if x.strip()]
DATABASE_URL = os.getenv("DATABASE_URL", "")
SQLITE_PATH = os.getenv("SQLITE_PATH", "database.db")
PORT = int(os.getenv("PORT", "8000"))

# значения по умолчанию для настроек, которые админ меняет через /set
DEFAULTS = {
    "price": os.getenv("MEDIA_PRICE", "100"),      # звёзд за доступ к медиа
    "media_days": os.getenv("MEDIA_DAYS", "0"),    # 0 = навсегда
    "limit": os.getenv("SEARCH_LIMIT", "2"),       # поисков в час, 0 = без лимита
    "channel": os.getenv("CHANNEL", "@nedo_dev"),  # подписка снимает лимит, "-" = выключено
}
