import pytest
import yaml

from src import common_config
from src.config_root_schema import Settings


def test_environment_is_required_and_old_root_accounts_are_rejected():
    with pytest.raises(ValueError, match="environment"):
        Settings.model_validate({})
    with pytest.raises(ValueError, match="accounts"):
        Settings.model_validate({"environment": "development", "accounts": {"api_jwt_token": "old"}})


def test_service_credentials_are_independent_with_root_environment():
    loaded = Settings.model_validate(
        {"environment": "production", "clubs_service": {"accounts": {"api_key": "clubs-only"}}, "maps_service": {}}
    )
    assert loaded.clubs_service is not None
    assert loaded.clubs_service.accounts.api_key is not None
    assert loaded.clubs_service.accounts.api_key.get_secret_value() == "clubs-only"
    assert loaded.maps_service.accounts.api_key is None


@pytest.mark.parametrize("service", ["maps_service", "clubs_service", "timer_service"])
def test_service_cannot_silently_change_deployment_environment(service):
    with pytest.raises(ValueError, match=service):
        Settings.model_validate({"environment": "production", service: {"environment": "development"}})


def test_local_signing_key_is_forbidden_in_production():
    with pytest.raises(ValueError, match="local_signing_key"):
        Settings.model_validate({"environment": "production", "local_signing_key": "private"})
    assert (
        Settings.model_validate({"environment": "development", "local_signing_key": "private"}).local_signing_key
        is not None
    )


def test_settings_from_yaml(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "environment": "testing",
                "clubs_service": {
                    "accounts": {
                        "api_url": "http://accounts.local:8002",
                        "api_key": "secret",
                    }
                },
            }
        )
    )
    loaded = Settings.from_yaml(path)
    assert loaded.metrics is None
    assert loaded.clubs_service is not None
    assert loaded.clubs_service.accounts.api_url == "http://accounts.local:8002"


@pytest.mark.parametrize("in_docker", [False, True], ids=["host", "docker"])
@pytest.mark.parametrize("explicit_url", [False, True], ids=["default", "override"])
def test_postgres_connection_settings(monkeypatch, in_docker, explicit_url):
    monkeypatch.setattr(common_config, "is_running_in_docker", lambda: in_docker)
    host = "postgres" if in_docker else "127.0.0.1"
    schedule_url = f"postgresql+psycopg://postgres:postgres@{host}:5432/schedule"
    assistant_url = f"postgresql+psycopg://postgres:postgres@{host}:5432/schedule_assistant"
    timer_url = f"postgresql+psycopg://postgres:postgres@{host}:5432/timer"
    schedule = {}
    assistant = {"room_booking": {}}
    timer = {}
    if explicit_url:
        schedule_url = "postgresql+psycopg://custom:secret@db.example:5433/custom_schedule"
        assistant_url = "postgresql+psycopg://custom:secret@db.example:5433/custom_assistant"
        schedule["db_url"] = schedule_url
        assistant["db_url"] = assistant_url
        timer_url = "postgresql+psycopg://custom:secret@db.example:5433/custom_timer"
        timer["db_url"] = timer_url

    loaded = Settings.model_validate(
        {
            "environment": "development",
            "schedule_service": schedule,
            "schedule_assistant_service": assistant,
            "timer_service": timer,
        }
    )

    assert loaded.schedule_service is not None
    assert loaded.schedule_assistant_service is not None
    assert loaded.schedule_service.db_url.get_secret_value() == schedule_url
    assert loaded.schedule_assistant_service.db_url.get_secret_value() == assistant_url
    assert loaded.timer_service is not None
    assert loaded.timer_service.db_url.get_secret_value() == timer_url


def test_postgres_urls_optional_in_schema():
    definitions = Settings.model_json_schema()["$defs"]
    for service in ("ScheduleSettings", "ScheduleAssistantSettings", "TimerSettings"):
        assert "db_url" not in definitions[service].get("required", [])


def test_settings_save_schema(tmp_path):
    schema_path = tmp_path / "settings.schema.yaml"
    Settings.save_schema(schema_path)

    saved = yaml.safe_load(schema_path.read_text(encoding="utf-8"))
    assert saved["$schema"] == "https://json-schema.org/draft-07/schema"
    assert saved["title"] == "Settings"
    assert "properties" in saved


def test_production_accounts_and_default_neighbors_use_internal_gateway():
    root = Settings.model_validate(
        {
            "environment": "production",
            "events_service": {},
            "schedule_assistant_service": {},
            "schedule_service": {"schedule_assistant": {}, "room_booking": {}},
            "music_room_service": {},
            "music_room_bot_service": {"bot_token": "fixture"},
            "printers_bot_service": {"bot_token": "fixture"},
        }
    )
    assert (
        root.events_service is not None
        and root.schedule_assistant_service is not None
        and root.schedule_service is not None
        and root.music_room_service is not None
    )
    assert root.events_service.accounts.api_url == "http://gateway:8080/accounts/v0"
    assert root.events_service.clubs.api_url == "http://gateway:8080/clubs/v0"
    assert root.schedule_assistant_service.room_booking.api_url == "http://gateway:8080/room-booking/v0"
    assert root.schedule_service.schedule_assistant is not None
    assert root.schedule_service.schedule_assistant.api_url == "http://gateway:8080/schedule-assistant/v0"
    assert root.music_room_service.music_room_bot.api_url == "http://gateway:8080/music-room-bot/v0"
    assert root.music_room_bot_service is not None and root.printers_bot_service is not None
    assert root.music_room_bot_service.music_room.api_url == "http://gateway:8080/music-room/v0"
    assert root.printers_bot_service.printers.api_url == "http://gateway:8080/printers/v0"


def test_development_keeps_explicit_neighbors():
    root = Settings.model_validate(
        {
            "environment": "development",
            "schedule_service": {"events": {}, "music_room": {"api_url": "http://localhost:8026"}},
        }
    )
    schedule = root.schedule_service
    assert schedule is not None and schedule.events is not None and schedule.music_room is not None
    assert schedule.events.api_url == "https://api.innohassle.ru/events/v0"
    assert schedule.music_room.api_url == "http://localhost:8026"
    assert schedule.accounts.api_url == "https://api.innohassle.ru/accounts/v0"
