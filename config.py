import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Config:
    mattermost_url: str
    bot_token: str
    slash_command_token: str
    port: int
    db_path: str
    realtime_poll_interval: int  # seconds

    @classmethod
    def from_env(cls) -> "Config":
        required = {
            "MATTERMOST_URL": os.getenv("MATTERMOST_URL"),
            "MATTERMOST_BOT_TOKEN": os.getenv("MATTERMOST_BOT_TOKEN"),
            "SLASH_COMMAND_TOKEN": os.getenv("SLASH_COMMAND_TOKEN"),
        }
        missing = [k for k, v in required.items() if not v]
        if missing:
            raise EnvironmentError(
                f"Missing required environment variables: {', '.join(missing)}"
            )

        return cls(
            mattermost_url=required["MATTERMOST_URL"].rstrip("/"),
            bot_token=required["MATTERMOST_BOT_TOKEN"],
            slash_command_token=required["SLASH_COMMAND_TOKEN"],
            port=int(os.getenv("BOT_PORT", "8080")),
            db_path=os.getenv("DB_PATH", "data/bot.db"),
            realtime_poll_interval=int(os.getenv("REALTIME_POLL_INTERVAL", "60")),
        )
