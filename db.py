"""Всё состояние бота лежит здесь. Таблицы с префиксом anon_, чтобы не мешать чужим в общей базе."""
import itertools
import re
import sqlite3
import time

import config

FOREVER = -1

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS anon_users (
        user_id BIGINT PRIMARY KEY, username TEXT, first_name TEXT,
        created BIGINT NOT NULL, last_seen BIGINT NOT NULL,
        banned_until BIGINT NOT NULL DEFAULT 0, ban_reason TEXT NOT NULL DEFAULT '',
        media_until BIGINT NOT NULL DEFAULT 0,
        searches INTEGER NOT NULL DEFAULT 0, reset_at BIGINT NOT NULL DEFAULT 0)""",
    "CREATE TABLE IF NOT EXISTS anon_queue (user_id BIGINT PRIMARY KEY, joined BIGINT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS anon_dialogs (
        id {ID}, user1 BIGINT NOT NULL, user2 BIGINT NOT NULL,
        started BIGINT NOT NULL, ended BIGINT NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS anon_pairs (
        user_id BIGINT PRIMARY KEY, partner_id BIGINT NOT NULL, dialog_id BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS anon_messages (
        id {ID}, dialog_id BIGINT NOT NULL, from_id BIGINT NOT NULL, to_id BIGINT NOT NULL,
        kind TEXT NOT NULL, body TEXT NOT NULL, file_id TEXT NOT NULL, ts BIGINT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS anon_msg_from ON anon_messages (from_id, id)",
    "CREATE INDEX IF NOT EXISTS anon_msg_dialog ON anon_messages (dialog_id, id)",
    """CREATE TABLE IF NOT EXISTS anon_reports (
        id {ID}, reporter BIGINT NOT NULL, reported BIGINT NOT NULL, dialog_id BIGINT NOT NULL,
        reason TEXT NOT NULL, ts BIGINT NOT NULL, done INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS anon_payments (
        id {ID}, user_id BIGINT NOT NULL, amount INTEGER NOT NULL, charge_id TEXT NOT NULL UNIQUE,
        ts BIGINT NOT NULL, refunded INTEGER NOT NULL DEFAULT 0)""",
    "CREATE TABLE IF NOT EXISTS anon_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS anon_watch (
        admin_id BIGINT NOT NULL, target_id BIGINT NOT NULL, PRIMARY KEY (admin_id, target_id))""",
    """CREATE TABLE IF NOT EXISTS anon_cooldowns (
        user_id BIGINT NOT NULL, action TEXT NOT NULL, ts BIGINT NOT NULL,
        PRIMARY KEY (user_id, action))""",
]


def now() -> int:
    return int(time.time())


class Database:
    def __init__(self, url: str = "", path: str = "database.db"):
        self.url, self.path = url, path
        self.pg = url.startswith(("postgres://", "postgresql://"))
        self.pool = None
        self.conn = None

    async def connect(self):
        if self.pg:
            import asyncpg
            self.pool = await asyncpg.create_pool(self.url, min_size=1, max_size=5)
        else:
            self.conn = sqlite3.connect(self.path, isolation_level=None)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA journal_mode=WAL")
            # встроенный lower() не понимает кириллицу
            self.conn.create_function("lower", 1, lambda s: s.lower() if s else s)
        id_type = "BIGSERIAL PRIMARY KEY" if self.pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
        for statement in SCHEMA:
            await self.run(statement.replace("{ID}", id_type))
        if not self.pg:
            await self._import_old()

    async def close(self):
        if self.pool:
            await self.pool.close()
        if self.conn:
            self.conn.close()

    async def _import_old(self):
        """Переносит пользователей и блокировки из базы старого бота, если она в том же файле."""
        tables = {r["name"] for r in await self.all("SELECT name FROM sqlite_master WHERE type='table'")}
        if "users" not in tables or await self.setting("old_imported"):
            return
        columns = {r["name"] for r in await self.all("PRAGMA table_info(users)")}
        if {"user_id", "username", "first_name"} <= columns:
            await self.run(
                "INSERT OR IGNORE INTO anon_users (user_id, username, first_name, created, last_seen) "
                "SELECT user_id, username, first_name, ?, ? FROM users", now(), now())
            if "blocks" in tables:
                await self.run("UPDATE anon_users SET banned_until = -1 "
                               "WHERE user_id IN (SELECT user_id FROM blocks)")
                await self.run(
                    "INSERT OR IGNORE INTO anon_users (user_id, created, last_seen, banned_until) "
                    "SELECT user_id, ?, ?, -1 FROM blocks", now(), now())
        await self.set_setting("old_imported", "1")

    # ---------- низкий уровень ----------
    def _sql(self, sql: str) -> str:
        if not self.pg:
            return sql
        counter = itertools.count(1)
        return re.sub(r"\?", lambda _: f"${next(counter)}", sql)

    async def run(self, sql, *args):
        if self.pg:
            await self.pool.execute(self._sql(sql), *args)
        else:
            self.conn.execute(sql, args)

    async def all(self, sql, *args) -> list[dict]:
        if self.pg:
            return [dict(r) for r in await self.pool.fetch(self._sql(sql), *args)]
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    async def one(self, sql, *args) -> dict | None:
        rows = await self.all(sql, *args)
        return rows[0] if rows else None

    async def count(self, sql, *args) -> int:
        row = await self.one(sql, *args)
        return int(next(iter(row.values())) or 0)

    # ---------- пользователи ----------
    async def touch(self, user_id, username, first_name):
        t = now()
        await self.run(
            "INSERT INTO anon_users (user_id, username, first_name, created, last_seen) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (user_id) DO UPDATE SET "
            "username = excluded.username, first_name = excluded.first_name, last_seen = excluded.last_seen",
            user_id, username or "", first_name or "", t, t)

    async def user(self, user_id):
        return await self.one("SELECT * FROM anon_users WHERE user_id = ?", user_id)

    async def is_banned(self, user_id) -> bool:
        u = await self.user(user_id)
        return bool(u) and (u["banned_until"] == FOREVER or u["banned_until"] > now())

    async def ban(self, user_id, until, reason=""):
        t = now()
        await self.run(
            "INSERT INTO anon_users (user_id, created, last_seen, banned_until, ban_reason) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (user_id) DO UPDATE SET "
            "banned_until = excluded.banned_until, ban_reason = excluded.ban_reason",
            user_id, t, t, until, reason)

    async def has_media(self, user_id) -> bool:
        u = await self.user(user_id)
        return bool(u) and (u["media_until"] == FOREVER or u["media_until"] > now())

    async def set_media(self, user_id, until):
        await self.run("UPDATE anon_users SET media_until = ? WHERE user_id = ?", until, user_id)

    async def cooldown(self, user_id, action, seconds) -> bool:
        """True, если действие ещё на паузе."""
        row = await self.one("SELECT ts FROM anon_cooldowns WHERE user_id = ? AND action = ?", user_id, action)
        if row and now() - row["ts"] < seconds:
            return True
        await self.run(
            "INSERT INTO anon_cooldowns (user_id, action, ts) VALUES (?, ?, ?) "
            "ON CONFLICT (user_id, action) DO UPDATE SET ts = excluded.ts", user_id, action, now())
        return False

    # ---------- очередь и диалоги ----------
    async def pair(self, user_id):
        return await self.one("SELECT partner_id, dialog_id FROM anon_pairs WHERE user_id = ?", user_id)

    async def leave(self, user_id):
        """Убирает из очереди и завершает диалог. Возвращает id собеседника или None."""
        await self.run("DELETE FROM anon_queue WHERE user_id = ?", user_id)
        p = await self.pair(user_id)
        if not p:
            return None
        await self.run("DELETE FROM anon_pairs WHERE dialog_id = ?", p["dialog_id"])
        await self.run("UPDATE anon_dialogs SET ended = ? WHERE id = ?", now(), p["dialog_id"])
        return p["partner_id"]

    async def match(self, user_id):
        """Соединяет с первым в очереди или ставит в очередь. Вызывать под общим локом."""
        if await self.pair(user_id):
            return None
        row = await self.one(
            "SELECT user_id FROM anon_queue WHERE user_id != ? ORDER BY joined, user_id LIMIT 1", user_id)
        if not row:
            await self.run("INSERT INTO anon_queue (user_id, joined) VALUES (?, ?) "
                           "ON CONFLICT (user_id) DO NOTHING", user_id, now())
            return None
        other = row["user_id"]
        await self.run("DELETE FROM anon_queue WHERE user_id IN (?, ?)", user_id, other)
        d = await self.one("INSERT INTO anon_dialogs (user1, user2, started) VALUES (?, ?, ?) RETURNING id",
                           user_id, other, now())
        await self.run("INSERT INTO anon_pairs (user_id, partner_id, dialog_id) VALUES (?, ?, ?), (?, ?, ?)",
                       user_id, other, d["id"], other, user_id, d["id"])
        return other

    async def last_dialog(self, user_id):
        return await self.one(
            "SELECT * FROM anon_dialogs WHERE user1 = ? OR user2 = ? ORDER BY id DESC LIMIT 1", user_id, user_id)

    # ---------- сообщения ----------
    async def log(self, dialog_id, from_id, to_id, kind, body, file_id):
        row = await self.one(
            "INSERT INTO anon_messages (dialog_id, from_id, to_id, kind, body, file_id, ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
            dialog_id, from_id, to_id, kind, body, file_id, now())
        return row["id"]

    async def watchers(self, *user_ids) -> list[int]:
        marks = ",".join("?" * (len(user_ids) + 1))
        rows = await self.all(f"SELECT DISTINCT admin_id FROM anon_watch WHERE target_id IN ({marks})", 0, *user_ids)
        return [r["admin_id"] for r in rows]

    # ---------- настройки ----------
    async def setting(self, key) -> str:
        row = await self.one("SELECT value FROM anon_settings WHERE key = ?", key)
        return row["value"] if row else config.DEFAULTS.get(key, "")

    async def set_setting(self, key, value):
        await self.run("INSERT INTO anon_settings (key, value) VALUES (?, ?) "
                       "ON CONFLICT (key) DO UPDATE SET value = excluded.value", key, value)


db = Database(config.DATABASE_URL, config.SQLITE_PATH)
