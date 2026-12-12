import datetime as dtm
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from src.common_datetime import MOSCOW_TZ, moscow_now
from tests.conftest_auth import MakeUserToken
from tests.conftest_runtime_settings import MUSIC_ROOM_API_KEY, MUSIC_ROOM_BOT_TOKEN


def notification_body(future: bool = True) -> dict:
    start = moscow_now().replace(tzinfo=None) + dtm.timedelta(hours=1 if future else -1)
    return {
        "telegram_id": 1001,
        "booking_id": 1,
        "time_start": start.isoformat(),
        "time_end": (start + dtm.timedelta(hours=1)).isoformat(),
    }


def test_notification_accepts_bot_credentials_and_skips_outdated():
    from src.music_room_bot.webserver import app

    bot = AsyncMock()
    app.state.bot = bot
    with TestClient(app) as client:
        for token in (MUSIC_ROOM_BOT_TOKEN, f"1001:{MUSIC_ROOM_BOT_TOKEN}"):
            response = client.post(
                "/booking/notify", headers={"Authorization": f"Bearer {token}"}, json=notification_body()
            )
            assert response.status_code == 200
        assert bot.send_message.await_count == 2
        assert bot.send_message.call_args.args[0] == 1001
        response = client.post(
            "/booking/notify",
            headers={"Authorization": f"Bearer {MUSIC_ROOM_BOT_TOKEN}"},
            json=notification_body(False),
        )
        assert response.status_code == 200
        assert bot.send_message.await_count == 2


def test_notification_uses_moscow_wall_time_at_the_utc_day_boundary(monkeypatch: pytest.MonkeyPatch):
    from src.music_room_bot import webserver

    now = dtm.datetime(2030, 1, 6, 22, tzinfo=dtm.UTC)
    monkeypatch.setattr(webserver, "moscow_now", lambda: now.astimezone(MOSCOW_TZ))
    bot = AsyncMock()
    webserver.app.state.bot = bot
    with TestClient(webserver.app) as client:
        response = client.post(
            "/booking/notify",
            headers={"Authorization": f"Bearer {MUSIC_ROOM_BOT_TOKEN}"},
            json={
                "telegram_id": 1001,
                "booking_id": 1,
                "time_start": "2030-01-07T01:30:00",
                "time_end": "2030-01-07T02:30:00",
            },
        )
    assert response.status_code == 200
    assert "It will start in 30 minutes" in bot.send_message.call_args.args[1]
    assert "Your booking time: 01:30 - 02:30" in bot.send_message.call_args.args[1]


def test_notification_rejects_non_bot_credentials(make_user_token: MakeUserToken):
    from src.music_room_bot.webserver import app

    bot = AsyncMock()
    app.state.bot = bot
    user_token = make_user_token(uid="test-user-1", email="test-user-1@innopolis.university")
    with TestClient(app) as client:
        for token in (None, MUSIC_ROOM_API_KEY, user_token, "wrong-token", f"abc:{MUSIC_ROOM_BOT_TOKEN}"):
            response = client.post(
                "/booking/notify",
                headers={"Authorization": f"Bearer {token}"} if token else {},
                json=notification_body(),
            )
            assert response.status_code == 401
    bot.send_message.assert_not_called()
