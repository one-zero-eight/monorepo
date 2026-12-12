from pathlib import Path

from pydantic import Field, SecretStr

from src.common_config import OptionalServiceToServiceSettings, ServiceSettingsBase, default_postgres_url
from src.common_pydantic import BaseSchema


class SportSettings(BaseSchema):
    """Innopolis Sport integration settings."""

    enabled: bool = True
    api_url: str = "https://sport.innopolis.university/api/v3"
    "URL of the Sport v3 API"


class ScheduleSettings(ServiceSettingsBase):
    """Settings for the Schedule service."""

    app_root_path: str = "/schedule/v0"
    db_url: SecretStr = Field(
        default_factory=lambda: default_postgres_url(database="schedule"),
        examples=[
            "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/schedule",
            "postgresql+psycopg://postgres:postgres@postgres:5432/schedule",
        ],
    )
    "PostgreSQL database connection URL"
    predefined_dir: Path = Path("src/schedule/predefined")
    "Path to the directory with predefined ICS data"
    music_room_integration: OptionalServiceToServiceSettings = Field(default_factory=OptionalServiceToServiceSettings)
    "InNoHassle Music Room integration settings"
    sport_integration: SportSettings = Field(default_factory=SportSettings)
    "Innopolis Sport integration settings"
    events_integration: OptionalServiceToServiceSettings = Field(default_factory=OptionalServiceToServiceSettings)
    "InNoHassle Events integration settings"
    room_booking_integration: OptionalServiceToServiceSettings = Field(default_factory=OptionalServiceToServiceSettings)
    "InNoHassle Room Booking integration settings"
    schedule_assistant_integration: OptionalServiceToServiceSettings = Field(
        default_factory=OptionalServiceToServiceSettings
    )
    "Schedule Assistant integration settings"
