from pathlib import Path

from pydantic import Field, SecretStr

from src.common_config import ServiceSettingsBase, ServiceToServiceSettings, default_postgres_url
from src.common_pydantic import BaseSchema


class MusicRoomSettings(ServiceToServiceSettings):
    pass


class SportSettings(BaseSchema):
    """Innopolis Sport integration settings."""

    api_url: str = "https://sport.innopolis.university/api/v3"
    "URL of the Sport v3 API"


class EventsSettings(ServiceToServiceSettings):
    pass


class RoomBookingIntegrationSettings(ServiceToServiceSettings):
    pass


class ScheduleAssistantIntegrationSettings(ServiceToServiceSettings):
    pass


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
    music_room: MusicRoomSettings | None = None
    "InNoHassle Music Room integration settings"
    sport: SportSettings = Field(default_factory=SportSettings)
    "Innopolis Sport integration settings"
    events: EventsSettings | None = None
    "InNoHassle Events integration settings"
    room_booking: RoomBookingIntegrationSettings | None = None
    "InNoHassle Room Booking integration settings"
    schedule_assistant: ScheduleAssistantIntegrationSettings | None = None
    "Schedule Assistant integration settings"
