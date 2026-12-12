from pydantic import Field, SecretStr

from src.common_config import ServiceSettingsBase, default_postgres_url


class MusicRoomServiceSettings(ServiceSettingsBase):
    db_url: SecretStr = Field(
        default_factory=lambda: default_postgres_url(database="music_room"),
        examples=[
            "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/music_room",
            "postgresql+psycopg://postgres:postgres@postgres:5432/music_room",
        ],
    )
    "PostgreSQL database connection URL"
    api_key: SecretStr
    "API key for service-to-service access to the Music Room API (e.g. Schedule service)"
    bot_token: SecretStr
    "Token of the Music Room Telegram bot from @BotFather, used to verify requests from the bot"
    bot_webhook_url: str = "http://127.0.0.1:8027"
    "URL of the Music Room bot notification webserver"
