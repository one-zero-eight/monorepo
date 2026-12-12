import datetime as dtm
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from scripts.service_openapi import select_service_operations
from src.accounts_runtime import get_accounts
from src.clients.music_room_bot import MusicRoomBotClient
from src.common_datetime import MOSCOW_TZ, moscow_now
from tests.conftest_runtime_settings import MUSIC_ROOM_API_KEY, MUSIC_ROOM_BOT_TOKEN

PATH = "/s2s/booking/notify"


def notification_body(future: bool = True) -> dict:
    start = moscow_now().replace(tzinfo=None) + dtm.timedelta(hours=1 if future else -1)
    return {
        "telegram_id": 1001,
        "booking_id": 1,
        "time_start": start.isoformat(),
        "time_end": (start + dtm.timedelta(hours=1)).isoformat(),
    }


def test_notification_accepts_exact_s2s_independent_of_subject_and_skips_outdated(make_service_token, caplog):
    from src.music_room_bot.webserver import app

    bot = AsyncMock()
    app.state.bot = bot
    with TestClient(app) as client:
        assert get_accounts("music-room-bot").key_set is not None
        for subject in ("music-room-api", "different-caller"):
            token = make_service_token("music-room-bot/s2s", sub=subject)
            response = client.post(PATH, headers={"Authorization": f"Bearer {token}"}, json=notification_body())
            assert response.status_code == 200
            assert token not in caplog.text
        assert bot.send_message.await_count == 2
        assert bot.send_message.call_args.args[0] == 1001
        response = client.post(
            PATH,
            headers={"Authorization": f"Bearer {make_service_token('music-room-bot/s2s')}"},
            json=notification_body(False),
        )
        assert response.status_code == 200
        assert bot.send_message.await_count == 2
        assert client.post("/booking/notify", json=notification_body()).status_code == 404
        assert '"actor": null' in caplog.text
        assert '"telegram_id": 1001' in caplog.text
        schema = app.openapi()
        selected = select_service_operations("music_room_bot", schema)
        assert set(selected["paths"]) == {PATH}
        assert schema["paths"][PATH]["post"]["x-accepts"] == ["ServiceJWT(music-room-bot/s2s, act_sub=all)"]


def test_notification_uses_moscow_wall_time_at_the_utc_day_boundary(
    monkeypatch: pytest.MonkeyPatch, make_service_token
):
    from src.music_room_bot import webserver

    now = dtm.datetime(2030, 1, 6, 22, tzinfo=dtm.UTC)
    monkeypatch.setattr(webserver, "moscow_now", lambda: now.astimezone(MOSCOW_TZ))
    bot = AsyncMock()
    webserver.app.state.bot = bot
    with TestClient(webserver.app) as client:
        response = client.post(
            PATH,
            headers={"Authorization": f"Bearer {make_service_token('music-room-bot/s2s')}"},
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


@pytest.mark.parametrize(
    "scope",
    [
        "users",
        "music-room/s2s",
        "music-room/bot",
        "music-room/ai-tools",
        "music-room-bot",
        "music-room-bot/bot",
        "music-room-bot/s2s:507f1f77bcf86cd799439011",
    ],
)
def test_notification_rejects_other_profiles_and_bound_s2s(make_service_token, scope):
    from src.music_room_bot.webserver import app

    bot = AsyncMock()
    app.state.bot = bot
    with TestClient(app) as client:
        response = client.post(
            PATH, headers={"Authorization": f"Bearer {make_service_token(scope)}"}, json=notification_body()
        )
        assert response.status_code == (403 if scope == "music-room-bot/bot" else 401)
    bot.send_message.assert_not_called()


def test_notification_rejects_user_old_or_expired_credentials_and_identity_overrides(
    make_service_token, make_user_token
):
    from src.music_room_bot.webserver import app

    bot = AsyncMock()
    app.state.bot = bot
    with TestClient(app) as client:
        for token in (
            None,
            MUSIC_ROOM_API_KEY,
            MUSIC_ROOM_BOT_TOKEN,
            f"1001:{MUSIC_ROOM_BOT_TOKEN}",
            "wrong-token",
            make_service_token("music-room-bot/s2s", expires_in_seconds=-1),
        ):
            response = client.post(
                PATH, headers={"Authorization": f"Bearer {token}"} if token else {}, json=notification_body()
            )
            assert response.status_code == 401
        user = make_user_token("507f1f77bcf86cd799439011", "guard-author@innopolis.university")
        assert (
            client.post(PATH, headers={"Authorization": f"Bearer {user}"}, json=notification_body()).status_code == 403
        )
        bound = make_service_token("music-room-bot/s2s", actor="507f1f77bcf86cd799439011")
        assert (
            client.post(PATH, headers={"Authorization": "Bearer " + bound}, json=notification_body()).status_code == 403
        )
    bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_reminder_sender_uses_actual_s2s_receiver_and_retry_can_duplicate_after_lost_response(
    make_service_token, monkeypatch
):
    from src.music_room import notifications
    from src.music_room.modules.bookings.schemas import ViewBooking
    from src.music_room_bot.webserver import app

    bot = AsyncMock()
    app.state.bot = bot
    monkeypatch.setattr(notifications, "RETRY_DELAY_SECONDS", 0)
    calls = []
    with TestClient(app):
        receiver = httpx.ASGITransport(app=app)

        async def boundary(request):
            calls.append(request)
            response = await receiver.handle_async_request(request)
            if len(calls) == 1:
                raise httpx.ReadTimeout("Response lost after delivery", request=request)
            return response

        async with httpx.AsyncClient(transport=httpx.MockTransport(boundary)) as http:
            client = MusicRoomBotClient(
                http, "http://receiver", headers={"Authorization": "Bearer " + make_service_token("music-room-bot/s2s")}
            )
            start = moscow_now().replace(tzinfo=None) + dtm.timedelta(hours=1)
            booking = ViewBooking(
                id=1, user_id=1, user_alias="test", time_start=start, time_end=start + dtm.timedelta(hours=1)
            )
            await notifications.notify_user_about_booking(client, 1001, booking)
        assert len(calls) == 2
        assert all(request.url.path == PATH for request in calls)
        # Preserve the existing at-least-once retry contract, never claim exactly-once Telegram delivery.
        assert bot.send_message.await_count == 2
        assert calls[0].content == calls[1].content
