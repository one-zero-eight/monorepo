from pydantic import Field, SecretStr

from src.common_config import Environment, MongoDatabaseSettings
from src.common_pydantic import BaseSchema


class PrintersBotSettings(BaseSchema):
    environment: Environment = Environment.DEVELOPMENT
    "App environment flag"
    bot_token: SecretStr
    "Token from BotFather"
    api_url: str = "http://127.0.0.1:8028"
    "URL of the Printers API"
    mongo: MongoDatabaseSettings = Field(default_factory=MongoDatabaseSettings)
    "MongoDB connection for FSM storage"
    fsm_database_name: str = "db"
    "MongoDB database name for FSM"
    fsm_collection_name: str = "aiogram_fsm"
    "MongoDB collection name for FSM"
    help_video_id: str | None = None
    "ID of the video to send as help message"
    proxy_url: SecretStr | None = Field(None, examples=["protocol://user:password@host:port"])
    "Proxy URL for the bot session"
