from pathlib import Path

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
    assistant = {"room_booking_integration": {}}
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


@pytest.mark.parametrize("environment", list(common_config.Environment))
@pytest.mark.asyncio
async def test_default_gateway_is_the_same_in_every_environment(environment):
    from src.accounts_runtime import accounts_client
    from src.auth.service_to_service import ServiceToServiceAuth

    root = Settings(environment=environment)
    async with accounts_client("events", common_config.AccountsSettings(), root) as accounts:
        assert accounts.api_url == "https://api.innohassle.ru/accounts/v0"
        auth = ServiceToServiceAuth(accounts, common_config.ServiceToServiceSettings(), audience="music-room")
        assert auth.api_url == "https://api.innohassle.ru/music-room/v0"
        target = common_config.ServiceToServiceSettings(api_url="http://gateway:8080/clubs/v0")
        assert ServiceToServiceAuth(accounts, target, audience="clubs").api_url == target.api_url


@pytest.mark.asyncio
async def test_disabled_local_target_is_not_initialized_in_production():
    from src.accounts_runtime import accounts_client
    from src.auth.service_to_service import optional_service_client
    from src.clients.events import EventsClient

    root = Settings(environment=common_config.Environment.PRODUCTION)
    target = common_config.OptionalServiceToServiceSettings(enabled=False, api_url="http://127.0.0.1:8021")
    async with (
        accounts_client("schedule", common_config.AccountsSettings(), root) as accounts,
        optional_service_client(accounts, target, "events", EventsClient) as client,
    ):
        assert client is None


def test_example_uses_local_urls_and_disables_optional_integrations():
    path = Path(__file__).parents[1] / "settings.example.yaml"
    root = Settings.from_yaml(path)
    assert root.events_service is not None
    assert root.events_service.clubs_integration.api_url == "http://127.0.0.1:8014"
    assert root.events_service.accounts.api_key is None
    assert root.when2meet_service is not None and not root.when2meet_service.room_booking_integration.enabled
    assert root.schedule_assistant_service is not None
    assert not root.schedule_assistant_service.room_booking_integration.enabled
    assert root.music_room_service is not None and not root.music_room_service.music_room_bot_integration.enabled
    assert root.schedule_service is not None
    schedule = root.schedule_service
    assert not schedule.schedule_assistant_integration.enabled
    assert not schedule.sport_integration.enabled
    assert not schedule.events_integration.enabled
    assert not schedule.room_booking_integration.enabled
    assert not schedule.music_room_integration.enabled
    for name, service in yaml.safe_load(path.read_text()).items():
        if name.endswith("_service"):
            assert service["accounts"]["api_url"] == "http://127.0.0.1:8002"
            for key, integration in service.items():
                if key.endswith("_integration"):
                    assert integration["api_url"].startswith("http://127.0.0.1")


@pytest.mark.parametrize(
    "invalid", [{"clubs": {}}, {"clubs_integration": {"api_key": "not-here"}}, {"clubs_integration": {"api_url": ""}}]
)
def test_ambiguous_names_and_per_integration_keys_are_rejected(invalid):
    with pytest.raises(ValueError, match="events_service"):
        Settings.model_validate({"environment": "development", "events_service": invalid})
