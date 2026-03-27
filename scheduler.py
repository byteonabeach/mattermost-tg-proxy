import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import aiohttp
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from config import Config
from database import Database, Subscription
from mattermost_client import MattermostClient
from telegram_scraper import TelegramPost, TelegramScraper

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

REALTIME_JOB_ID = "realtime_poll"


class PollingScheduler:
    """
    Two operating modes per Mattermost channel:

    Realtime (interval_minutes == 0):
        Every REALTIME_POLL_INTERVAL seconds the bot fetches new posts
        from Telegram and immediately posts each one to Mattermost.

    Digest (interval_minutes > 0):
        New posts are collected into a queue.  Every interval_minutes
        the queue is flushed and delivered as a single digest message.
    """

    def __init__(self, config: Config, db: Database):
        self.config = config
        self.db = db
        self._scheduler = AsyncIOScheduler()
        self._session: aiohttp.ClientSession | None = None
        self._scraper: TelegramScraper | None = None
        self._mm: MattermostClient | None = None

    async def start(self):
        self._session = aiohttp.ClientSession()
        self._scraper = TelegramScraper(self._session)
        self._mm = MattermostClient(
            self.config.mattermost_url,
            self.config.bot_token,
            self._session,
        )

        self._scheduler.add_job(
            self._poll_all,
            IntervalTrigger(seconds=self.config.realtime_poll_interval),
            id=REALTIME_JOB_ID,
            max_instances=1,
            coalesce=True,
        )

        settings_map: dict[str, int] = {}
        for sub in await self.db.all_subscriptions():
            if sub.mm_channel_id not in settings_map:
                settings = await self.db.get_settings(sub.mm_channel_id)
                settings_map[sub.mm_channel_id] = settings.interval_minutes

        for mm_channel_id, interval in settings_map.items():
            if interval > 0:
                self._add_digest_job(mm_channel_id, interval)

        self._scheduler.start()
        logger.info(
            "Scheduler started (poll every %ss).", self.config.realtime_poll_interval
        )

    async def stop(self):
        self._scheduler.shutdown(wait=False)
        if self._session:
            await self._session.close()

    async def on_interval_changed(self, mm_channel_id: str, interval_minutes: int):
        """Call this after saving a new interval to the DB."""
        job_id = f"digest_{mm_channel_id}"

        if self._scheduler.get_job(job_id):
            self._scheduler.remove_job(job_id)

        if interval_minutes > 0:
            self._add_digest_job(mm_channel_id, interval_minutes)
            logger.info(
                "Digest job set for %s every %d min.", mm_channel_id, interval_minutes
            )
        else:
            logger.info("Realtime mode set for %s.", mm_channel_id)

    def _add_digest_job(self, mm_channel_id: str, interval_minutes: int):
        self._scheduler.add_job(
            self._flush_digest,
            IntervalTrigger(minutes=interval_minutes),
            id=f"digest_{mm_channel_id}",
            args=[mm_channel_id, interval_minutes],
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )

    async def _poll_all(self):
        """Fetch new posts for every subscription; route to realtime or queue."""
        subscriptions = await self.db.all_subscriptions()
        if not subscriptions:
            return

        tasks = [self._poll_subscription(sub) for sub in subscriptions]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for sub, result in zip(subscriptions, results):
            if isinstance(result, Exception):
                logger.error(
                    "Error polling @%s for channel %s: %s",
                    sub.tg_channel,
                    sub.mm_channel_id,
                    result,
                )

    async def _poll_subscription(self, sub: Subscription):
        assert self._scraper is not None and self._mm is not None

        posts, valid, _title = await self._scraper.fetch_new_posts(
            sub.tg_channel, after_id=sub.last_post_id
        )

        if not valid:
            logger.warning(
                "Channel @%s appears invalid/private — skipping.", sub.tg_channel
            )
            return

        if not posts:
            return

        settings = await self.db.get_settings(sub.mm_channel_id)

        for post in posts:
            if settings.interval_minutes == 0:
                await self._mm.post_tg_message(sub.mm_channel_id, post)
            else:
                await self.db.enqueue_post(
                    mm_channel_id=sub.mm_channel_id,
                    tg_channel=sub.tg_channel,
                    post_id=post.post_id,
                    post_text=post.text,
                    post_url=post.url,
                    post_date=post.date,
                    has_media=post.has_media,
                    media_type=post.media_type,
                    media_url=post.media_url,
                )

            await self.db.update_last_post_id(sub.id, post.post_id)

        logger.debug(
            "Fetched %d new post(s) from @%s → channel %s",
            len(posts),
            sub.tg_channel,
            sub.mm_channel_id,
        )

    async def _flush_digest(self, mm_channel_id: str, interval_minutes: int):
        """Collect queued posts and send a single digest message."""
        assert self._mm is not None

        rows = await self.db.flush_digest_queue(mm_channel_id)
        if not rows:
            logger.debug("Nothing in digest queue for %s.", mm_channel_id)
            return

        posts_by_channel: dict[str, list[TelegramPost]] = defaultdict(list)
        for row in rows:
            posts_by_channel[row["tg_channel"]].append(
                TelegramPost(
                    channel=row["tg_channel"],
                    channel_title=row.get("channel_title", "") or row["tg_channel"],
                    post_id=row["post_id"],
                    text=row["post_text"] or "",
                    date=datetime.fromisoformat(row["post_date"]).replace(
                        tzinfo=timezone.utc
                    ),
                    url=row["post_url"],
                    has_media=bool(row["has_media"]),
                    media_type=row["media_type"] or "",
                    media_url=row.get("media_url", "") or "",
                )
            )

        await self._mm.post_digest(
            mm_channel_id, dict(posts_by_channel), interval_minutes
        )
        logger.info(
            "Digest sent to %s: %d post(s) across %d channel(s).",
            mm_channel_id,
            len(rows),
            len(posts_by_channel),
        )
