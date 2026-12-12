import os
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import ConfigDict, Field, SecretStr, model_validator

from src.board_games.config_schema import BoardGamesSettings
from src.clubs.config_schema import ClubsSettings
from src.common_config import ApiSettings, BaseSchema, Environment, ServiceSettingsBase, default_api_url
from src.events.config_schema import EventsSettings
from src.forms.config_schema import FormsSettings
from src.guard.config_schema import GuardSettings
from src.maps.config_schema import MapsSettings
from src.music_room.config_schema import MusicRoomServiceSettings
from src.music_room_bot.config_schema import MusicRoomBotSettings
from src.printers.config_schema import PrintersSettings
from src.printers_bot.config_schema import PrintersBotSettings
from src.room_booking.config_schema import RoomBookingSettings
from src.schedule.config_schema import ScheduleSettings
from src.schedule_assistant.config_schema import ScheduleAssistantSettings
from src.student_affairs.config_schema import StudentAffairsSettings
from src.tabletennis.config_schema import TabletennisSettings
from src.timer.config_schema import TimerSettings
from src.when2meet.config_schema import When2MeetSettings


class MetricsSettings(BaseSchema):
    """Shared metrics endpoint settings."""

    api_key: SecretStr
    "Bearer token required to access service metrics"


class Settings(BaseSchema):
    model_config = ConfigDict(hide_input_in_errors=True)

    schema_: str | None = Field(default=None, alias="$schema", init=False)
    environment: Environment
    "Deployment environment for the entire process"
    local_signing_key: SecretStr | None = None
    "Optional development-only Ed25519 PEM key"
    metrics: MetricsSettings | None = None
    "Shared metrics endpoint settings"

    maps_service: MapsSettings = Field(default_factory=MapsSettings)
    clubs_service: ClubsSettings | None = None
    events_service: EventsSettings | None = None
    student_affairs_service: StudentAffairsSettings | None = None
    board_games_service: BoardGamesSettings | None = None
    when2meet_service: When2MeetSettings | None = None
    timer_service: TimerSettings | None = None
    tabletennis_service: TabletennisSettings | None = None
    guard_service: GuardSettings | None = None
    forms_service: FormsSettings | None = None
    room_booking_service: RoomBookingSettings | None = None
    schedule_service: ScheduleSettings | None = None
    schedule_assistant_service: ScheduleAssistantSettings | None = None
    music_room_service: MusicRoomServiceSettings | None = None
    music_room_bot_service: MusicRoomBotSettings | None = None
    printers_service: PrintersSettings | None = None
    printers_bot_service: PrintersBotSettings | None = None

    @model_validator(mode="after")
    def configure_endpoints(self) -> Settings:
        if self.environment == Environment.PRODUCTION and self.local_signing_key is not None:
            raise ValueError("local_signing_key is forbidden in production")
        for service in vars(self).values():
            if not isinstance(service, ServiceSettingsBase):
                continue
            for name, endpoint in vars(service).items():
                if isinstance(endpoint, ApiSettings) and "api_url" not in endpoint.model_fields_set:
                    endpoint.api_url = default_api_url(name.replace("_", "-"), self.environment)
        return self

    @classmethod
    def from_yaml(cls, path: Path) -> Settings:
        with open(path, encoding="utf-8") as f:
            yaml_config = yaml.safe_load(f)

        return cls.model_validate(yaml_config)

    @classmethod
    def save_schema(cls, path: Path) -> None:
        with open(path, "w", encoding="utf-8") as f:
            schema = {"$schema": "https://json-schema.org/draft-07/schema", **cls.model_json_schema()}
            yaml.dump(schema, f, sort_keys=False)


@lru_cache(maxsize=1)
def _load_root_settings_cached(path: Path) -> Settings:
    return Settings.from_yaml(path)


def load_root_settings(path: Path | None = None) -> Settings:
    if path is None:
        path = Path(os.getenv("SETTINGS_PATH", "settings.yaml"))
    return _load_root_settings_cached(path.expanduser().resolve())


def require_not_none[T](value: T | None, message: str = "Expected non-None value") -> T:
    if value is None:  # pragma: no cover
        raise ValueError(message)  # pragma: no cover
    return value  # pragma: no cover
