import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import aiohttp
from bs4 import BeautifulSoup, Tag

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


@dataclass
class TelegramPost:
    channel: str
    post_id: int
    text: str
    date: datetime
    url: str
    channel_title: str = ""
    has_media: bool = False
    media_type: str = ""
    media_url: str = ""
    forwarded_from: str = ""
    poll_question: str = ""
    extra_links: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not self.text and not self.has_media and not self.poll_question


class TelegramScraper:
    def __init__(self, session: aiohttp.ClientSession):
        self._session = session

    async def fetch_new_posts(
        self, channel: str, after_id: int = 0
    ) -> tuple[list[TelegramPost], bool, str]:
        """
        Returns (posts_newer_than_after_id, channel_is_valid, channel_title).
        Posts are sorted by post_id ascending (oldest first).
        """
        channel = channel.lstrip("@").strip()
        url = f"https://t.me/s/{channel}"
        try:
            async with self._session.get(
                url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                if resp.status == 404:
                    return [], False, ""
                if resp.status != 200:
                    logger.warning("t.me/%s returned HTTP %s", channel, resp.status)
                    return [], True, ""  # treat as transient error
                html = await resp.text()
        except aiohttp.ClientError as exc:
            logger.error("Network error fetching t.me/s/%s: %s", channel, exc)
            return [], True, ""

        soup = BeautifulSoup(html, "lxml")
        channel_title = self._parse_channel_title(soup) or channel
        posts = self._parse(soup, channel, after_id, channel_title)
        return posts, True, channel_title

    async def validate_channel(self, channel: str) -> tuple[bool, str]:
        """Returns (is_valid, channel_title)."""
        channel = channel.lstrip("@").strip()
        url = f"https://t.me/s/{channel}"
        try:
            async with self._session.get(
                url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                if resp.status != 200:
                    return False, ""
                html = await resp.text()
                soup = BeautifulSoup(html, "lxml")
                title = self._parse_channel_title(soup) or channel
                return True, title
        except aiohttp.ClientError:
            return False, ""

    def _parse_channel_title(self, soup: BeautifulSoup) -> str:
        """Extract the human-readable channel name from the page."""
        el = soup.find("div", class_="tgme_channel_info_header_title")
        if el:
            return el.get_text(strip=True)
        meta = soup.find("meta", property="og:title")
        if meta and meta.get("content"):
            return str(meta["content"]).strip()
        return ""

    def _parse(
        self, soup: BeautifulSoup, channel: str, after_id: int, channel_title: str
    ) -> list[TelegramPost]:
        messages: list[TelegramPost] = []

        for div in soup.find_all("div", class_="tgme_widget_message"):
            post = self._parse_message(div, channel, channel_title)
            if post is None:
                continue
            if post.post_id <= after_id:
                continue
            if post.is_empty():
                continue
            messages.append(post)

        return sorted(messages, key=lambda p: p.post_id)

    def _parse_message(
        self, div: Tag, channel: str, channel_title: str
    ) -> Optional["TelegramPost"]:
        data_post = div.get("data-post", "")
        if not data_post:
            return None
        try:
            post_id = int(str(data_post).rsplit("/", 1)[-1])
        except (ValueError, IndexError):
            return None

        text_div = div.find("div", class_="tgme_widget_message_text")
        if text_div:
            for br in text_div.find_all("br"):
                br.replace_with("\n")
            raw_text = text_div.get_text(separator="", strip=False).strip()
        else:
            raw_text = ""

        time_tag = div.find("time")
        if time_tag and time_tag.get("datetime"):
            try:
                date = datetime.fromisoformat(str(time_tag["datetime"]))
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
            except ValueError:
                date = datetime.now(tz=timezone.utc)
        else:
            date = datetime.now(tz=timezone.utc)

        has_media = False
        media_type = ""
        media_url = ""

        photo_wrap = div.find("a", class_=re.compile(r"tgme_widget_message_photo_wrap"))
        if photo_wrap:
            has_media, media_type = True, "photo"
            style = photo_wrap.get("style", "")
            m = re.search(r"url\(['\"]?(https?://[^'\")\s]+)['\"]?\)", str(style))
            if m:
                media_url = m.group(1)

        if not has_media:
            video_player = div.find(
                "div", class_=re.compile(r"tgme_widget_message_video_player")
            )
            if video_player:
                has_media, media_type = True, "video"
                video_tag = video_player.find("video")
                if video_tag:
                    if video_tag.get("src"):
                        media_url = str(video_tag["src"])
                    elif video_tag.get("poster"):
                        media_url = str(video_tag["poster"])

        if not has_media:
            doc_div = div.find(
                "div", class_=re.compile(r"tgme_widget_message_document")
            )
            if doc_div:
                has_media, media_type = True, "document"
                doc_link = div.find(
                    "a", class_=re.compile(r"tgme_widget_message_document_wrap")
                )
                if doc_link and doc_link.get("href"):
                    media_url = str(doc_link["href"])

        if not has_media and div.find(
            "div", class_=re.compile(r"tgme_widget_message_sticker")
        ):
            has_media, media_type = True, "sticker"

        if not has_media and div.find(
            "div", class_=re.compile(r"tgme_widget_message_audio")
        ):
            has_media, media_type = True, "audio"

        if not has_media and div.find(
            "div", class_=re.compile(r"tgme_widget_message_voice")
        ):
            has_media, media_type = True, "voice"

        if not has_media and div.find(
            "div", class_=re.compile(r"tgme_widget_message_gif")
        ):
            has_media, media_type = True, "GIF"

        poll_div = div.find("div", class_="tgme_widget_message_poll")
        poll_question = ""
        if poll_div:
            q = poll_div.find("div", class_="question")
            poll_question = q.get_text(strip=True) if q else "📊 Poll"

        fwd_div = div.find("div", class_="tgme_widget_message_forwarded_from")
        forwarded_from = fwd_div.get_text(strip=True) if fwd_div else ""

        post_url = f"https://t.me/{channel}/{post_id}"

        return TelegramPost(
            channel=channel,
            channel_title=channel_title,
            post_id=post_id,
            text=raw_text,
            date=date,
            url=post_url,
            has_media=has_media,
            media_type=media_type,
            media_url=media_url,
            forwarded_from=forwarded_from,
            poll_question=poll_question,
        )
