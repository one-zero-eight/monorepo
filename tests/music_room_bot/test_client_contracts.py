import asyncio
import datetime as dtm
import json

import httpx
import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Update, User
from pydantic import SecretStr

from src.auth.service_to_service import ServiceToServiceAuth
from src.clients.music_room import ApiError
from src.clients.music_room_bot import BookingInfo, MusicRoomBotClient
from src.common_aiogram import user_api_middleware
from src.common_config import ServiceToServiceSettings
from src.common_datetime import MOSCOW_TZ
from src.music_room_bot.api_client import MusicRoomApi, MusicRoomUserApi
from src.music_room_bot.filters import RegisteredUserFilter
from tests.conftest_runtime_settings import MUSIC_ROOM_BOT_TOKEN


@pytest.mark.asyncio
async def test_filter_and_callback_use_the_same_sender():
    dispatcher = Dispatcher()
    dispatcher.update.outer_middleware(user_api_middleware)

    @dispatcher.callback_query(RegisteredUserFilter())
    async def handle(_callback: CallbackQuery, api: MusicRoomUserApi, api_user_id: int):
        assert api_user_id == 42
        return await api.get_user_bookings()

    def boundary(request):
        assert request.headers["X-Telegram-User-Id"] == "1001"
        if request.url.path == "/users/me":
            return httpx.Response(
                200,
                json={
                    "id": 42,
                    "email": "alice@innopolis.university",
                    "telegram_id": 1001,
                    "status": "free",
                    "is_using_music_room": True,
                },
            )
        return httpx.Response(200, json=[])

    sender = User(id=1001, is_bot=False, first_name="Alice", username="alice")
    callback = CallbackQuery(id="1", from_user=sender, chat_instance="9999", data="bookings")
    async with Bot(MUSIC_ROOM_BOT_TOKEN) as bot, httpx.AsyncClient(transport=httpx.MockTransport(boundary)) as http:
        api_client = MusicRoomApi(http, "https://api.test")
        assert (
            await dispatcher.feed_update(bot, Update(update_id=1, callback_query=callback), api_client=api_client) == []
        )


@pytest.mark.asyncio
async def test_per_request_actor_and_process_token_do_not_leak_between_users_or_background(caller_accounts):
    captured = []

    def boundary(request):
        captured.append(request)
        if request.url.path == "/bookings/form_schedule":
            return httpx.Response(200, content=b"PNG", headers={"Content-Type": "image/png"})
        if request.url.path.endswith("/export"):
            return httpx.Response(
                200,
                content=b"DOCX",
                headers={
                    "Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "Content-Disposition": 'attachment; filename="users.docx"',
                },
            )
        if request.url.path.endswith("/set_status"):
            return httpx.Response(200, json={"status": "success"})
        return httpx.Response(200, json=[])

    caller_accounts.api_key = SecretStr("inh_svc_test-process-token")
    auth = ServiceToServiceAuth(
        caller_accounts, ServiceToServiceSettings(api_url="https://api.innohassle.ru"), audience="music-room"
    )
    async with httpx.AsyncClient(auth=auth, transport=httpx.MockTransport(boundary)) as http:
        factory = MusicRoomApi(http, auth.api_url)
        api = factory.for_user(1001)
        other = factory.for_user(1002)
        await api.get_user_bookings()
        await api.get_daily_bookings("2030-01-07")
        await other.get_user_bookings()
        await api.get_image_schedule(dtm.date(2030, 1, 7))
        await factory.export_users_for_receptionists()
        await other.export_users()
        assert [r.headers.get("X-Telegram-User-Id") for r in captured] == ["1001", "1001", "1002", "1001", None, "1002"]
        assert all(r.headers["Authorization"] == "Bearer inh_svc_test-process-token" for r in captured)
        assert captured[-2].url.path == "/users/export"
        assert captured[-1].url.path == "/users/export"
        assert all("as_bot" not in r.url.params for r in captured)
        assert "Authorization" not in http.headers
        assert "X-Telegram-User-Id" not in http.headers
        assert all(r.extensions["timeout"]["read"] == 5 for r in captured)
        caller_accounts.api_key = SecretStr("inh_svc_updated-process-token")
        await asyncio.gather(api.get_user_bookings(), other.get_user_bookings())
        assert {r.headers["X-Telegram-User-Id"] for r in captured[-2:]} == {"1001", "1002"}
        assert all(r.headers["Authorization"] == "Bearer inh_svc_updated-process-token" for r in captured[-2:])


@pytest.mark.asyncio
async def test_admin_status_carries_requester_separately_from_target(caller_accounts):
    from src.clients.music_room import UserStatus

    captured = []

    def boundary(request):
        captured.append(request)
        return httpx.Response(200, json={"status": "success"})

    caller_accounts.api_key = SecretStr("inh_svc_test-process-token")
    auth = ServiceToServiceAuth(
        caller_accounts, ServiceToServiceSettings(api_url="https://api.innohassle.ru"), audience="music-room"
    )
    async with httpx.AsyncClient(auth=auth, transport=httpx.MockTransport(boundary)) as http:
        api = MusicRoomApi(http, auth.api_url).for_user(1001)
        assert await api.set_user_status(1002, UserStatus.SENIOR)
        request = captured[0]
        assert request.headers["X-Telegram-User-Id"] == "1001"
        assert request.url.params["telegram_id"] == "1002"
        assert "as_bot" not in request.url.params
        assert request.headers["Authorization"] == "Bearer inh_svc_test-process-token"


@pytest.mark.asyncio
async def test_api_to_bot_generated_request_uses_s2s_without_recipient_impersonation():
    captured = []

    def boundary(request):
        captured.append(request)
        return httpx.Response(200, content=b"null", headers={"Content-Type": "application/json"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(boundary)) as http:
        client = MusicRoomBotClient(
            http,
            "https://music-room-bot.test",
            headers={"Authorization": "Bearer " + "inh_svc_test-process-token"},
            timeout=5,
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
    assert request.url.path == "/s2s/booking/notify"
    assert request.headers["Authorization"] == "Bearer inh_svc_test-process-token"
    assert "X-Telegram-User-Id" not in request.headers
    assert "X-Innohassle-User-Id" not in request.headers
    assert json.loads(request.content) == {
        "telegram_id": 1001,
        "booking_id": 42,
        "time_start": "2030-01-07T10:00:00",
        "time_end": "2030-01-07T11:00:00",
    }
    assert request.extensions["timeout"]["read"] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 400, 403, 409])
async def test_registration_sends_identity_only_in_credentials(caller_accounts, status):
    captured = []

    def boundary(request):
        captured.append(request)
        if status != 200:
            return httpx.Response(status, json={"detail": "Registration rejected"})
        return httpx.Response(
            200,
            json={
                "id": 1,
                "telegram_id": 1001,
                "email": "self@innopolis.university",
                "name": "Self",
                "alias": "self",
                "status": "free",
                "is_using_music_room": True,
            },
        )

    caller_accounts.api_key = SecretStr("inh_svc_test-process-token")
    auth = ServiceToServiceAuth(
        caller_accounts, ServiceToServiceSettings(api_url="https://api.innohassle.ru"), audience="music-room"
    )
    async with httpx.AsyncClient(auth=auth, transport=httpx.MockTransport(boundary)) as http:
        api = MusicRoomApi(http, auth.api_url).for_user(1001)
        result = await api.start_registration()
        assert result[0] is (True if status == 200 else False if status == 409 else None)
        assert len(captured) == 1
        request = captured[0]
        assert request.method == "POST" and request.url.path == "/auth/registration"
        assert request.url.query == b"" and request.content == b""
        assert request.headers["X-Telegram-User-Id"] == "1001"
        assert request.headers["Authorization"] == "Bearer inh_svc_test-process-token"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 503])
async def test_lookup_propagates_credential_and_upstream_errors(status):
    transport = httpx.MockTransport(lambda request: httpx.Response(status, text="unavailable"))
    async with httpx.AsyncClient(transport=transport) as http:
        api = MusicRoomApi(http, "https://api.test").for_user(1001)
        with pytest.raises(ApiError) as error:
            await api.get_me()
    assert error.value.status_code == status
