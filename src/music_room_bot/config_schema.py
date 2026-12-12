import datetime as dtm

from pydantic import Field, SecretStr

from src.common_config import MongoDatabaseSettings, ServiceSettingsBase, ServiceToServiceSettings


class MusicRoomBotSettings(ServiceSettingsBase):
    bot_token: SecretStr
    "Bot token from @BotFather"
    music_room_integration: ServiceToServiceSettings = Field(default_factory=ServiceToServiceSettings)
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
