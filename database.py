import os
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

import aiosqlite


@dataclass
class Subscription:
    id: int
    mm_channel_id: str
    tg_channel: str
    channel_title: str
    last_post_id: int
    added_at: datetime


@dataclass
class ChannelSettings:
    mm_channel_id: str
    interval_minutes: int  # 0 = realtime


SCHEMA = """
CREATE TABLE IF NOT EXISTS subscriptions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    mm_channel_id   TEXT NOT NULL,
    tg_channel      TEXT NOT NULL COLLATE NOCASE,
    channel_title   TEXT DEFAULT "",
    last_post_id    INTEGER DEFAULT 0,
    added_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(mm_channel_id, tg_channel)
);

CREATE TABLE IF NOT EXISTS channel_settings (
    mm_channel_id   TEXT PRIMARY KEY,
    interval_minutes INTEGER DEFAULT 0,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS digest_queue (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    mm_channel_id   TEXT NOT NULL,
    tg_channel      TEXT NOT NULL,
    post_id         INTEGER NOT NULL,
    post_text       TEXT,
    post_url        TEXT,
    post_date       TIMESTAMP,
    has_media       INTEGER DEFAULT 0,
    media_type      TEXT DEFAULT '',
    media_url       TEXT DEFAULT "",
    queued_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


class Database:
    def __init__(self, db_path: str):
        self.db_path = db_path

    async def init(self):
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(SCHEMA)
            await db.commit()

    async def add_subscription(
        self, mm_channel_id: str, tg_channel: str, channel_title: str = ""
    ) -> bool:
        """Returns True if added, False if already existed."""
        async with aiosqlite.connect(self.db_path) as db:
            try:
                await db.execute(
                    "INSERT INTO subscriptions (mm_channel_id, tg_channel, channel_title) VALUES (?, ?, ?)",
                    (mm_channel_id, tg_channel.lstrip("@"), channel_title),
                )
                await db.commit()
                return True
            except aiosqlite.IntegrityError:
                return False

    async def remove_subscription(self, mm_channel_id: str, tg_channel: str) -> bool:
        """Returns True if removed, False if didn't exist."""
        async with aiosqlite.connect(self.db_path) as db:
            cur = await db.execute(
                "DELETE FROM subscriptions WHERE mm_channel_id=? AND tg_channel=? COLLATE NOCASE",
                (mm_channel_id, tg_channel.lstrip("@")),
            )
            await db.commit()
            return cur.rowcount > 0

    async def list_subscriptions(self, mm_channel_id: str) -> list[Subscription]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM subscriptions WHERE mm_channel_id=? ORDER BY added_at",
                (mm_channel_id,),
            )
            rows = await cur.fetchall()
            return [
                Subscription(
                    id=r["id"],
                    mm_channel_id=r["mm_channel_id"],
                    tg_channel=r["tg_channel"],
                    channel_title=r["channel_title"] or r["tg_channel"],
                    last_post_id=r["last_post_id"],
                    added_at=datetime.fromisoformat(r["added_at"]),
                )
                for r in rows
            ]

    async def all_subscriptions(self) -> list[Subscription]:
        """All subscriptions across all channels — used by the scheduler."""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM subscriptions ORDER BY mm_channel_id, tg_channel"
            )
            rows = await cur.fetchall()
            return [
                Subscription(
                    id=r["id"],
                    mm_channel_id=r["mm_channel_id"],
                    tg_channel=r["tg_channel"],
                    channel_title=r["channel_title"] or r["tg_channel"],
                    last_post_id=r["last_post_id"],
                    added_at=datetime.fromisoformat(r["added_at"]),
                )
                for r in rows
            ]

    async def update_last_post_id(self, subscription_id: int, post_id: int):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE subscriptions SET last_post_id=? WHERE id=?",
                (post_id, subscription_id),
            )
            await db.commit()

    async def get_settings(self, mm_channel_id: str) -> ChannelSettings:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM channel_settings WHERE mm_channel_id=?",
                (mm_channel_id,),
            )
            row = await cur.fetchone()
            if row:
                return ChannelSettings(
                    mm_channel_id=row["mm_channel_id"],
                    interval_minutes=row["interval_minutes"],
                )
            return ChannelSettings(mm_channel_id=mm_channel_id, interval_minutes=0)

    async def set_interval(self, mm_channel_id: str, interval_minutes: int):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO channel_settings (mm_channel_id, interval_minutes)
                VALUES (?, ?)
                ON CONFLICT(mm_channel_id) DO UPDATE
                    SET interval_minutes=excluded.interval_minutes,
                        updated_at=CURRENT_TIMESTAMP
                """,
                (mm_channel_id, interval_minutes),
            )
            await db.commit()

    async def enqueue_post(
        self,
        mm_channel_id: str,
        tg_channel: str,
        post_id: int,
        post_text: str,
        post_url: str,
        post_date: datetime,
        has_media: bool,
        media_type: str,
        media_url: str = "",
    ):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT OR IGNORE INTO digest_queue
                    (mm_channel_id, tg_channel, post_id, post_text, post_url, post_date, has_media, media_type, media_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mm_channel_id,
                    tg_channel,
                    post_id,
                    post_text,
                    post_url,
                    post_date.isoformat(),
                    int(has_media),
                    media_type,
                ),
            )
            await db.commit()

    async def flush_digest_queue(self, mm_channel_id: str) -> list[dict]:
        """Retrieve and clear pending posts for a channel."""
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                """
                SELECT * FROM digest_queue
                WHERE mm_channel_id=?
                ORDER BY tg_channel, post_id
                """,
                (mm_channel_id,),
            )
            rows = await cur.fetchall()
            if rows:
                await db.execute(
                    "DELETE FROM digest_queue WHERE mm_channel_id=?",
                    (mm_channel_id,),
                )
                await db.commit()
            return [dict(r) for r in rows]
