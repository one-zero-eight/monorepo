from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from tests.metrics import assert_metrics_contract


def test_music_room_app_startup(music_room_client: TestClient):
    response = music_room_client.get("/openapi.json")
    assert response.status_code == 200
    assert response.json()["info"]["title"] == "InNoHassle Music room API"
    assert_metrics_contract(music_room_client, "music_room")


def test_music_room_openapi_keeps_public_paths(music_room_client: TestClient):
    paths = music_room_client.get("/openapi.json").json()["paths"]
    assert set(paths) == {
        "/auth/registration",
        "/auth/is_user_exists",
        "/music-room.ics",
        "/users/{user_id}/bookings.ics",
        "/bookings/",
        "/bookings/{booking_id}",
        "/bookings/my_bookings",
        "/bookings/form_schedule",
        "/bookings/daily_bookings",
        "/users/export",
        "/users/",
        "/users/me",
        "/users/me/fill_profile",
        "/users/me/remaining_weekly_hours",
        "/users/me/remaining_daily_hours",
        "/users/user_id",
        "/users/sync_telegram_alias",
        "/users/get_user",
        "/users/set_status",
        "/users/is_using_music_room",
    }


@pytest.mark.asyncio
async def test_music_room_starts_without_reminders(monkeypatch, music_room_database_url):
    from src.music_room import app

    reminders = AsyncMock()
    monkeypatch.setattr(app.settings, "db_url", SecretStr(music_room_database_url))
    monkeypatch.setattr(app.settings.music_room_bot_integration, "enabled", False)
    monkeypatch.setattr(app, "run_booking_notifications", reminders)
    api = FastAPI()
    async with app.lifespan(api):
        assert api.state.sql_storage is not None
    reminders.assert_not_called()
