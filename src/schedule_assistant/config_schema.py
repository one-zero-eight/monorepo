from pydantic import Field, SecretStr

from src.common_config import ServiceSettingsBase, ServiceToServiceSettings, default_postgres_url


class RoomBookingSettings(ServiceToServiceSettings):
    pass


class ScheduleAssistantSettings(ServiceSettingsBase):
    """Settings for the Schedule Assistant service."""

    app_root_path: str = "/schedule-assistant/v0"
    moderator_emails: list[str] = Field(default_factory=list)
    "Innopolis emails allowed to access moderator-only endpoints"
    db_url: SecretStr = Field(
        default_factory=lambda: default_postgres_url(database="schedule_assistant"),
        examples=[
            "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/schedule_assistant",
            "postgresql+psycopg://postgres:postgres@postgres:5432/schedule_assistant",
        ],
    )
    "PostgreSQL database connection URL"
    room_booking: RoomBookingSettings = Field(default_factory=RoomBookingSettings)
    "Room Booking API integration settings"
