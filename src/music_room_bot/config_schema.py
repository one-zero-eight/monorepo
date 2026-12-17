import datetime as dtm

from pydantic import Field, SecretStr

from src.common_config import Environment, MongoDatabaseSettings
from src.common_pydantic import BaseSchema


class MusicRoomBotSettings(BaseSchema):
    environment: Environment = Environment.DEVELOPMENT
    "App environment flag"
    bot_token: SecretStr
    "Bot token from @BotFather"
    api_url: str = "http://127.0.0.1:8026"
    "URL of the Music Room API"
    webserver_port: int = 8027
    "Port of the notification webserver called by the Music Room API"
    support_contact: str = "@example"
    "Telegram handle shown to users who need to reach an administrator (e.g. banned users)"
    mongo: MongoDatabaseSettings = Field(default_factory=MongoDatabaseSettings)
    "MongoDB connection for FSM storage"
    fsm_database_name: str = "music_room_bot"
    "MongoDB database name for FSM"
    fsm_collection_name: str = "aiogram_fsm"
    "MongoDB collection name for FSM"
    users: list[int] = Field(default_factory=list)
    "Telegram IDs of receptionists who receive the weekly list of users"
    notification_time: dtm.time | None = None
    "Time of the weekly receptionist notification on Monday, according to UTC"
    proxy_url: SecretStr | None = Field(None, examples=["protocol://user:password@host:port"])
    "Proxy URL for the bot session"
    telegram_login_url: str = "https://innohassle.ru/account/connect-telegram"
    "URL for connecting a Telegram account to an InNoHassle account"
    telegram_bot_username: str = "InNoHassleBot"
    "Username of the Accounts bot in Telegram"
