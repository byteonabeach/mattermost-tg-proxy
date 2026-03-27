import logging
from datetime import datetime, timezone
from typing import Optional

import aiohttp

from telegram_scraper import TelegramPost

logger = logging.getLogger(__name__)

MEDIA_EMOJI = {
    "photo": "🖼",
    "video": "🎬",
    "document": "📎",
    "sticker": "🎭",
    "audio": "🎵",
    "voice": "🎤",
    "GIF": "🎞",
}


class MattermostClient:
    """Thin async wrapper around the Mattermost REST API."""

    def __init__(self, base_url: str, bot_token: str, session: aiohttp.ClientSession):
        self._base = base_url.rstrip("/")
        self._token = bot_token
        self._session = session

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    async def post_message(self, channel_id: str, text: str) -> bool:
        url = f"{self._base}/api/v4/posts"
        payload = {"channel_id": channel_id, "message": text}
        try:
            async with self._session.post(
                url,
                json=payload,
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status not in (200, 201):
                    body = await resp.text()
                    logger.error("MM post failed (%s): %s", resp.status, body[:200])
                    return False
                return True
        except aiohttp.ClientError as exc:
            logger.error("MM network error: %s", exc)
            return False

    def _display_name(self, post: TelegramPost) -> str:
        """Return the human-readable channel name."""
        return post.channel_title or post.channel

    def format_single_post(self, post: TelegramPost) -> str:
        """Format one Telegram post for Mattermost Markdown."""
        lines: list[str] = []

        name = self._display_name(post)
        lines.append(f"### 📣 {name}")

        if post.forwarded_from:
            lines.append(f"*↩ Forwarded from {post.forwarded_from}*")

        if post.text:
            lines.append(post.text)

        if post.poll_question:
            lines.append(f"📊 **Poll:** {post.poll_question}")

        if post.has_media:
            emoji = MEDIA_EMOJI.get(post.media_type, "📁")
            label = post.media_type or "media"
            if post.media_url:
                if post.media_type == "photo":
                    lines.append(f"![{label}]({post.media_url})")
                elif post.media_type == "video":
                    lines.append(f"{emoji} *[{label}]* — [открыть]({post.media_url})")
                else:
                    lines.append(f"{emoji} [{label}]({post.media_url})")
            else:
                lines.append(f"{emoji} *[{label}]*")

        ts = post.date.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines.append(f"\n[🔗 Открыть в Telegram]({post.url}) · {ts}")

        return "\n".join(lines)

    def format_digest(
        self,
        posts_by_channel: dict[str, list[TelegramPost]],
        interval_minutes: int,
    ) -> str:
        """Format a multi-channel digest message."""
        total = sum(len(p) for p in posts_by_channel.values())
        if total == 0:
            return ""

        period = (
            f"последние {interval_minutes} мин."
            if interval_minutes > 0
            else "последний опрос"
        )
        now = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines: list[str] = [
            f"## 📰 Telegram Digest — {now}",
            f"*{total} новых пост(ов) за {period}*",
            "---",
        ]

        for channel, posts in posts_by_channel.items():
            if not posts:
                continue
            name = posts[0].channel_title or channel
            lines.append(f"### 📣 {name} ({len(posts)} пост(ов))")
            for post in posts:
                ts = post.date.astimezone(timezone.utc).strftime("%H:%M UTC")
                if post.text:
                    body = post.text
                    if len(body) > 400:
                        body = body[:400].rsplit(" ", 1)[0] + "…"
                elif post.has_media:
                    emoji = MEDIA_EMOJI.get(post.media_type, "📁")
                    body = f"{emoji} [{post.media_type}]"
                    if post.media_url and post.media_type == "photo":
                        body += f" ![]({post.media_url})"
                    elif post.media_url:
                        body += f" [открыть]({post.media_url})"
                else:
                    body = post.poll_question or "*(нет текста)*"

                lines.append(f"**{ts}** — {body} ([→]({post.url}))")
            lines.append("")

        return "\n".join(lines)

    async def post_tg_message(self, channel_id: str, post: TelegramPost) -> bool:
        text = self.format_single_post(post)
        return await self.post_message(channel_id, text)

    async def post_digest(
        self,
        channel_id: str,
        posts_by_channel: dict[str, list[TelegramPost]],
        interval_minutes: int,
    ) -> bool:
        text = self.format_digest(posts_by_channel, interval_minutes)
        if not text:
            return True
        return await self.post_message(channel_id, text)
