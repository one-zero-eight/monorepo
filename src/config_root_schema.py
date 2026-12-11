import os
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import Field, SecretStr, model_validator

from src.board_games.config_schema import BoardGamesSettings
from src.clubs.config_schema import ClubsSettings
from src.common_config import BaseSchema, Environment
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


class AccountsSettings(BaseSchema):
    """InNoHassle Accounts integration settings"""

    api_url: str = "https://api.innohassle.ru/accounts/v0"
    "URL of the Accounts API"
    api_jwt_token: SecretStr
    "JWT token for accessing the Accounts API as a service"
    mock: bool = False
    """
    If true (development only), accept `Authorization: Bearer` values as JSON shaped like
    `UserTokenData` instead of validating a JWT. JWKS fetch is skipped.
    """


class MetricsSettings(BaseSchema):
    """Shared metrics endpoint settings."""

    api_key: SecretStr
    "Bearer token required to access service metrics"


class Settings(BaseSchema):
    schema_: str | None = Field(default=None, alias="$schema", init=False)
    accounts: AccountsSettings
    "Shared InNoHassle Accounts integration settings"
    metrics: MetricsSettings | None = None
    "Shared metrics endpoint settings"

    maps_service: MapsSettings = MapsSettings()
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
    def accounts_mock_requires_development(self) -> Settings:
        if not self.accounts.mock:
            return self
        contexts: list[tuple[str, Environment]] = [("maps_service", self.maps_service.environment)]
        if self.clubs_service is not None:
            contexts.append(("clubs_service", self.clubs_service.environment))
        if self.events_service is not None:
            contexts.append(("events_service", self.events_service.environment))
        if self.student_affairs_service is not None:
            contexts.append(("student_affairs_service", self.student_affairs_service.environment))
        if self.board_games_service is not None:
            contexts.append(("board_games_service", self.board_games_service.environment))
        if self.when2meet_service is not None:
            contexts.append(("when2meet_service", self.when2meet_service.environment))
        if self.timer_service is not None:
            contexts.append(("timer_service", self.timer_service.environment))
        if self.tabletennis_service is not None:
            contexts.append(("tabletennis_service", self.tabletennis_service.environment))
        if self.guard_service is not None:
            contexts.append(("guard_service", self.guard_service.environment))
        if self.forms_service is not None:
            contexts.append(("forms_service", self.forms_service.environment))
        if self.room_booking_service is not None:
            contexts.append(("room_booking_service", self.room_booking_service.environment))
        if self.schedule_service is not None:
            contexts.append(("schedule_service", self.schedule_service.environment))
        if self.schedule_assistant_service is not None:
            contexts.append(("schedule_assistant_service", self.schedule_assistant_service.environment))
        if self.music_room_service is not None:
            contexts.append(("music_room_service", self.music_room_service.environment))
        if self.music_room_bot_service is not None:
            contexts.append(("music_room_bot_service", self.music_room_bot_service.environment))
        if self.printers_service is not None:
            contexts.append(("printers_service", self.printers_service.environment))
        if self.printers_bot_service is not None:
            contexts.append(("printers_bot_service", self.printers_bot_service.environment))
        bad = [(name, env.value) for name, env in contexts if env != Environment.DEVELOPMENT]
        if bad:
            names = ", ".join(f"{n}={e}" for n, e in bad)
            raise ValueError(
                f"accounts.mock is allowed only when all configured services use environment={Environment.DEVELOPMENT.value!r}; got {names}"
            )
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
