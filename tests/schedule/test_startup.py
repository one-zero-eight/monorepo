import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.common_config import Environment
from tests.metrics import assert_metrics_contract


def test_schedule_app_startup(schedule_client: TestClient):
    response = schedule_client.get("/openapi.json")
    assert response.status_code == 200
    assert_metrics_contract(schedule_client, "schedule")


@pytest.mark.asyncio
async def test_disabled_integrations_do_not_open_local_targets_in_production(monkeypatch):
    from src.schedule import app

    monkeypatch.setattr(app.root_settings, "environment", Environment.PRODUCTION)
    monkeypatch.setattr(app.settings.accounts, "api_key", None)
    for target in (
        app.settings.events_integration,
        app.settings.music_room_integration,
        app.settings.room_booking_integration,
        app.settings.schedule_assistant_integration,
        app.settings.sport_integration,
    ):
        monkeypatch.setattr(target, "enabled", False)
        monkeypatch.setattr(target, "api_url", "http://127.0.0.1:8021")

    api = FastAPI()
    async with app.lifespan(api):
        assert api.state.events is None
        assert api.state.music_room is None
        assert api.state.room_booking is None
        assert api.state.sport_http is None
        assert await api.state.schedule_assistant.get_event_groups() == []
