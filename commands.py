import logging
from typing import Optional

import aiohttp
from aiohttp import web

from config import Config
from database import Database
from scheduler import PollingScheduler
from telegram_scraper import TelegramScraper

logger = logging.getLogger(__name__)

HELP_TEXT = """
**📡 Telegram → Mattermost Proxy — Commands**

| Command | Description |
|---|---|
| `/tgproxy add @channel` | Subscribe this channel to a Telegram channel |
| `/tgproxy remove @channel` | Unsubscribe |
| `/tgproxy list` | Show active subscriptions |
| `/tgproxy interval <minutes>` | Set posting interval (0 = realtime) |
| `/tgproxy status` | Show settings & subscription count |
| `/tgproxy help` | Show this message |

**Interval examples:**
- `interval 0` — post each message immediately as it arrives
- `interval 30` — send a digest every 30 minutes
- `interval 1440` — send a daily digest
""".strip()


def _ephemeral(text: str) -> web.Response:
    """Return an ephemeral Mattermost response (only visible to the invoking user)."""
    return web.json_response({"response_type": "ephemeral", "text": text})


def _in_channel(text: str) -> web.Response:
    """Return a response visible to everyone in the channel."""
    return web.json_response({"response_type": "in_channel", "text": text})


class CommandHandler:
    def __init__(
        self,
        config: Config,
        db: Database,
        scheduler: PollingScheduler,
        http_session: aiohttp.ClientSession,
    ):
        self.config = config
        self.db = db
        self.scheduler = scheduler
        self._scraper = TelegramScraper(http_session)

    async def handle(self, request: web.Request) -> web.Response:
        data = await request.post()

        if data.get("token") != self.config.slash_command_token:
            logger.warning("Invalid slash command token received.")
            raise web.HTTPForbidden()

        channel_id: str = data.get("channel_id", "")
        raw_text: str = data.get("text", "").strip()
        parts = raw_text.split()

        if not parts:
            return _ephemeral(HELP_TEXT)

        sub_command = parts[0].lower()
        args = parts[1:]

        dispatch = {
            "add": self._cmd_add,
            "remove": self._cmd_remove,
            "rm": self._cmd_remove,
            "list": self._cmd_list,
            "ls": self._cmd_list,
            "interval": self._cmd_interval,
            "status": self._cmd_status,
            "help": self._cmd_help,
        }

        handler = dispatch.get(sub_command)
        if handler is None:
            return _ephemeral(
                f"❓ Unknown sub-command `{sub_command}`. Type `/tgproxy help` for usage."
            )

        try:
            return await handler(channel_id, args)
        except Exception as exc:
            logger.exception("Error handling command %s: %s", sub_command, exc)
            return _ephemeral(f"⚠️ Internal error: {exc}")

    async def _cmd_add(self, channel_id: str, args: list[str]) -> web.Response:
        if not args:
            return _ephemeral("Usage: `/tgproxy add @channelname`")

        tg_channel = args[0].lstrip("@").strip()
        if not tg_channel:
            return _ephemeral("❌ Channel name cannot be empty.")

        is_valid, channel_title = await self._scraper.validate_channel(tg_channel)
        if not is_valid:
            return _ephemeral(
                f"❌ Could not access `@{tg_channel}`. "
                "Make sure it is a **public** Telegram channel."
            )

        added = await self.db.add_subscription(channel_id, tg_channel, channel_title)
        if not added:
            return _ephemeral(f"ℹ️ Already subscribed to `@{tg_channel}`.")

        settings = await self.db.get_settings(channel_id)
        mode = (
            "**realtime** (each post forwarded immediately)"
            if settings.interval_minutes == 0
            else f"**digest** every {settings.interval_minutes} minute(s)"
        )
        return _in_channel(
            f"✅ Subscribed to **@{tg_channel}**!\n"
            f"Current mode: {mode}.\n"
            f"Use `/tgproxy interval <minutes>` to change."
        )

    async def _cmd_remove(self, channel_id: str, args: list[str]) -> web.Response:
        if not args:
            return _ephemeral("Usage: `/tgproxy remove @channelname`")

        tg_channel = args[0].lstrip("@").strip()
        removed = await self.db.remove_subscription(channel_id, tg_channel)
        if removed:
            return _in_channel(f"🗑 Unsubscribed from **@{tg_channel}**.")
        return _ephemeral(f"ℹ️ No subscription found for `@{tg_channel}`.")

    async def _cmd_list(self, channel_id: str, _args: list[str]) -> web.Response:
        subs = await self.db.list_subscriptions(channel_id)
        if not subs:
            return _ephemeral(
                "No subscriptions yet. Use `/tgproxy add @channelname` to get started."
            )

        lines = ["**📡 Active Telegram subscriptions:**", ""]
        for sub in subs:
            name = sub.channel_title or sub.tg_channel
            lines.append(
                f"  **{name}** (@{sub.tg_channel}) *(last seen post #{sub.last_post_id})*"
            )

        settings = await self.db.get_settings(channel_id)
        mode = (
            "realtime"
            if settings.interval_minutes == 0
            else f"digest every {settings.interval_minutes} min"
        )
        lines += ["", f"**Mode:** {mode}"]
        return _ephemeral("\n".join(lines))

    async def _cmd_interval(self, channel_id: str, args: list[str]) -> web.Response:
        if not args:
            return _ephemeral(
                "Usage: `/tgproxy interval <minutes>`\n"
                "Use `0` for realtime, or a positive number for digest mode."
            )

        try:
            minutes = int(args[0])
            if minutes < 0:
                raise ValueError
        except ValueError:
            return _ephemeral("❌ Interval must be a non-negative integer (minutes).")

        await self.db.set_interval(channel_id, minutes)
        await self.scheduler.on_interval_changed(channel_id, minutes)

        if minutes == 0:
            msg = "⚡ Mode set to **realtime** — posts will appear immediately as they are published in Telegram."
        else:
            msg = (
                f"⏱ Mode set to **digest every {minutes} minute(s)** — "
                f"posts will be bundled and delivered on schedule."
            )
        return _in_channel(msg)

    async def _cmd_status(self, channel_id: str, _args: list[str]) -> web.Response:
        subs = await self.db.list_subscriptions(channel_id)
        settings = await self.db.get_settings(channel_id)

        mode = (
            "⚡ Realtime"
            if settings.interval_minutes == 0
            else f"⏱ Digest every {settings.interval_minutes} minute(s)"
        )
        return _ephemeral(
            f"**📊 Status**\n\n"
            f"**Mode:** {mode}\n"
            f"**Subscriptions:** {len(subs)} channel(s)\n"
            f"**Poll interval:** every {self.config.realtime_poll_interval}s"
        )

    async def _cmd_help(self, _channel_id: str, _args: list[str]) -> web.Response:
        return _ephemeral(HELP_TEXT)
