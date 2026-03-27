"""
Telegram → Mattermost Proxy Bot
Entry point — starts the aiohttp web server and the APScheduler.
"""

import asyncio
import logging
import os

import aiohttp
from aiohttp import web

from commands import CommandHandler
from config import Config
from database import Database
from scheduler import PollingScheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


async def main():
    config = Config.from_env()

    db = Database(config.db_path)
    await db.init()
    logger.info("Database ready at %s", config.db_path)

    http_session = aiohttp.ClientSession()
    scheduler = PollingScheduler(config, db)
    await scheduler.start()

    handler = CommandHandler(config, db, scheduler, http_session)

    app = web.Application()
    app.router.add_post("/commands", handler.handle)

    async def health(_req: web.Request) -> web.Response:
        return web.Response(text="ok")

    app.router.add_get("/health", health)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", config.port)
    await site.start()

    logger.info("Bot listening on http://0.0.0.0:%d/commands", config.port)
    logger.info("Mattermost: %s", config.mattermost_url)

    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
        await scheduler.stop()
        await http_session.close()


if __name__ == "__main__":
    asyncio.run(main())
