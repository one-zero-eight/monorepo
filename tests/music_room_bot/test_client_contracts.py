import datetime as dtm
import json

import httpx
import pytest

from src.clients.music_room_bot import BookingInfo, MusicRoomBotClient
from src.common_datetime import MOSCOW_TZ
from src.music_room_bot.api_client import MusicRoomApi
from tests.conftest_runtime_settings import MUSIC_ROOM_BOT_TOKEN


@pytest.mark.asyncio
async def test_public_and_per_user_calls_preserve_credentials_without_leaking_between_users():
    captured = []

    def boundary(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/bookings/form_schedule":
            return httpx.Response(200, content=b"PNG", headers={"Content-Type": "image/png"})
        return httpx.Response(200, json=[])

    api = MusicRoomApi("https://music-room.test", MUSIC_ROOM_BOT_TOKEN)
    await api.aclose()
    api._http = httpx.AsyncClient(transport=httpx.MockTransport(boundary))
    try:
        await api.get_user_bookings(1001)
        await api.get_daily_bookings("2030-01-07")
        await api.get_user_bookings(1002)
        await api.get_image_schedule(dtm.date(2030, 1, 7), 1001)
        assert [request.headers["Authorization"] for request in captured] == [
            f"Bearer 1001:{MUSIC_ROOM_BOT_TOKEN}",
            f"Bearer {MUSIC_ROOM_BOT_TOKEN}",
            f"Bearer 1002:{MUSIC_ROOM_BOT_TOKEN}",
            f"Bearer {MUSIC_ROOM_BOT_TOKEN}",
        ]
        assert "Authorization" not in api._http.headers
        assert all(request.extensions["timeout"]["read"] == 5 for request in captured)
    finally:
        await api.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (200, (True, "A user has been successfully registered.")),
        (400, (None, "A user did not connect telegram to the account.")),
        (409, (False, "A user is already registered.")),
    ],
)
async def test_registration_sends_identity_only_in_credentials(status_code: int, expected: tuple[bool | None, str]):
    captured = []

    def boundary(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if status_code != 200:
            return httpx.Response(status_code, json={"detail": "Registration rejected"})
        return httpx.Response(
            200,
            json={
                "id": 1,
                "telegram_id": 1001,
                "email": "test-user-1@innopolis.university",
                "name": "Test User One",
                "alias": "test_user_one",
                "status": "free",
                "is_using_music_room": True,
            },
        )

    api = MusicRoomApi("https://music-room.test", MUSIC_ROOM_BOT_TOKEN)
    await api.aclose()
    api._http = httpx.AsyncClient(transport=httpx.MockTransport(boundary))
    try:
        assert await api.start_registration(1001) == expected
        assert len(captured) == 1
        request = captured[0]
        assert request.method == "POST"
        assert request.url.path == "/auth/registration"
        assert request.headers["Authorization"] == f"Bearer 1001:{MUSIC_ROOM_BOT_TOKEN}"
        assert request.url.query == b""
        assert request.content == b""
    finally:
        await api.aclose()


@pytest.mark.asyncio
async def test_api_to_bot_generated_request_matches_standalone_webhook_contract():
    captured = []

    def boundary(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=b"null", headers={"Content-Type": "application/json"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(boundary)) as http:
        client = MusicRoomBotClient(
            http, "https://music-room-bot.test", credentials={"Bearer": MUSIC_ROOM_BOT_TOKEN}, timeout=5
        )
        await client.notifications_notify_user_about_booking(
            BookingInfo(
                telegram_id=1001,
                booking_id=42,
                time_start=dtm.datetime(2030, 1, 7, 10, tzinfo=MOSCOW_TZ).replace(tzinfo=None),
                time_end=dtm.datetime(2030, 1, 7, 11, tzinfo=MOSCOW_TZ).replace(tzinfo=None),
            )
        )
    request = captured[0]
    assert request.method == "POST"
    assert request.url.path == "/booking/notify"
    assert request.headers["Authorization"] == f"Bearer {MUSIC_ROOM_BOT_TOKEN}"
    assert json.loads(request.content) == {
        "telegram_id": 1001,
        "booking_id": 42,
        "time_start": "2030-01-07T10:00:00",
        "time_end": "2030-01-07T11:00:00",
    }
    assert request.extensions["timeout"]["read"] == 5
