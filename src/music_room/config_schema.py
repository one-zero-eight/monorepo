from pydantic import Field, SecretStr

from src.common_config import OptionalServiceToServiceSettings, ServiceSettingsBase, default_postgres_url


class MusicRoomServiceSettings(ServiceSettingsBase):
    db_url: SecretStr = Field(
        default_factory=lambda: default_postgres_url(database="music_room"),
        examples=[
            "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/music_room",
            "postgresql+psycopg://postgres:postgres@postgres:5432/music_room",
        ],
    )
    "PostgreSQL database connection URL"
    music_room_bot_integration: OptionalServiceToServiceSettings = Field(
        default_factory=OptionalServiceToServiceSettings
    )
