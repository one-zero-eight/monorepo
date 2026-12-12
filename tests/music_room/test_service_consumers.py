"""Real generated sender-to-receiver workflows; no Telegram polling or delivery."""

import datetime as dtm
import io

import httpx
import pytest
from icalendar import Calendar
from PIL import Image
from pydantic import SecretStr

from src.clients.music_room import TransportError, UserStatus
from src.common_config import ServiceToServiceSettings
from src.music_room_bot.api_client import MusicRoomApi
from tests.gateway_boundary import gateway_transport
from tests.music_room.conftest import REGISTERED_TELEGRAM_ID
from tests.music_room.test_bookings import booking_body
from tests.music_room.test_service_profiles import set_role


def test_actual_bot_adapter_registration_self_booking_png_usage_alias_and_background_export(
    music_room_client, make_internal_token, inh_accounts_mock_users, caller_accounts
):
    caller_accounts.api_key = SecretStr("inh_svc_music-room-bot-test-only")

    async def workflow():
        api = MusicRoomApi(ServiceToServiceSettings(api_url="https://api.innohassle.ru/music-room/v0"))
        api.start(
            caller_accounts,
            http=httpx.AsyncClient(
                transport=gateway_transport(
                    music_room_client.app,
                    "music-room",
                    {"inh_svc_music-room-bot-test-only": "music-room/bot music-room/s2s"},
                    inh_accounts_mock_users,
                    make_internal_token,
                )
            ),
        )
        try:
            assert (await api.start_registration(REGISTERED_TELEGRAM_ID))[0] is True
            assert (await api.start_registration(REGISTERED_TELEGRAM_ID))[0] is False
            assert (await api.start_registration(4242))[0] is None
            me = await api.get_me(REGISTERED_TELEGRAM_ID)
            assert me is not None
            assert await api.get_user_id(REGISTERED_TELEGRAM_ID) == me.id
            assert await api.sync_telegram_alias(REGISTERED_TELEGRAM_ID, "new_own_alias") == me.id
            assert (await api.fill_profile(REGISTERED_TELEGRAM_ID, "Test Musician", "new_own_alias"))[0] is True
            body = booking_body()
            start = dtm.datetime.fromisoformat(body["time_start"])
            end = dtm.datetime.fromisoformat(body["time_end"])
            success, booking = await api.book(REGISTERED_TELEGRAM_ID, start.date(), start.time(), end.time())
            assert success is True
            assert booking.user_id == me.id
            assert await api.get_remaining_daily_hours(
                REGISTERED_TELEGRAM_ID, start.date().isoformat()
            ) == pytest.approx(1)
            assert await api.get_remaining_weekly_hours(
                REGISTERED_TELEGRAM_ID, start.date().isoformat()
            ) == pytest.approx(3)
            assert (await api.get_daily_bookings(REGISTERED_TELEGRAM_ID, start.date().isoformat()))[0] is True
            week_start = start.date() - dtm.timedelta(days=start.weekday())
            png = await api.get_image_schedule(week_start, REGISTERED_TELEGRAM_ID)
            assert png is not None and png.startswith(bytes.fromhex("89504e470d0a1a0a"))
            # The historical renderer highlights by Telegram ID, not local SQL ID.
            with Image.open(io.BytesIO(png)) as image:
                colors = image.convert("RGB").getcolors(maxcolors=image.width * image.height)
                assert colors is not None and any(color == (203, 231, 203) for _, color in colors)
            mine = await api.get_user_bookings(REGISTERED_TELEGRAM_ID)
            assert mine is not None and [item["id"] for item in mine] == [booking.id]
            assert await api.export_users(REGISTERED_TELEGRAM_ID) is None  # ordinary actor is not an administrator
            document = await api.export_users_for_receptionists()
            assert document is not None and document[0].startswith(b"PK")
            assert document[1].endswith(".docx")
            assert await api.delete_booking(booking.id, REGISTERED_TELEGRAM_ID)
            assert await api.submit_still_using_answer(REGISTERED_TELEGRAM_ID, False)
            me = await api.get_me(REGISTERED_TELEGRAM_ID)
            assert me is not None and me.is_using_music_room is False
        finally:
            await api.aclose()

    music_room_client.portal.call(workflow)


def test_actual_admin_adapter_checks_requester_role_not_target_or_accounts_privilege(
    music_room_client, registered_user, bot_user_headers, make_internal_token, inh_accounts_mock_users, caller_accounts
):
    caller_accounts.api_key = SecretStr("inh_svc_music-room-bot-test-only")
    response = music_room_client.post(
        "/auth/registration", headers=bot_user_headers(2002), params={"telegram_id": 2002}
    )
    assert response.status_code == 200
    set_role(music_room_client, registered_user["id"], UserStatus.ADMIN)

    async def workflow():
        api = MusicRoomApi(ServiceToServiceSettings(api_url="https://api.innohassle.ru/music-room/v0"))
        api.start(
            caller_accounts,
            http=httpx.AsyncClient(
                transport=gateway_transport(
                    music_room_client.app,
                    "music-room",
                    {"inh_svc_music-room-bot-test-only": "music-room/bot music-room/s2s"},
                    inh_accounts_mock_users,
                    make_internal_token,
                )
            ),
        )
        try:
            assert await api.set_user_status(REGISTERED_TELEGRAM_ID, 2002, UserStatus.SENIOR)
            target = await api.get_me(2002)
            assert target is not None and target.status == UserStatus.SENIOR
            assert not await api.set_user_status(2002, REGISTERED_TELEGRAM_ID, UserStatus.BANNED)
            assert await api.get_all_users(2002) == []
            assert len(await api.get_all_users(REGISTERED_TELEGRAM_ID)) == 2
            assert await api.get_user(2002, telegram_id=REGISTERED_TELEGRAM_ID) is None
            assert await api.get_user(REGISTERED_TELEGRAM_ID, telegram_id=2002) is not None
            assert await api.export_users(REGISTERED_TELEGRAM_ID) is not None
        finally:
            await api.aclose()

    music_room_client.portal.call(workflow)


def test_schedule_adapter_actual_process_s2s_general_and_explicit_email_calendars(
    music_room_client, registered_user, bot_user_headers, make_internal_token, monkeypatch, caller_accounts
):
    from src.schedule.config import settings
    from src.schedule.modules.ics import utils
    from src.schedule.modules.users.schemas import ViewUser

    body = booking_body()
    assert (
        music_room_client.post("/bookings/", headers=bot_user_headers(REGISTERED_TELEGRAM_ID), json=body).status_code
        == 200
    )
    token = make_internal_token("music-room", scope="music-room/s2s", act_sub="all")
    monkeypatch.setattr(
        settings,
        "music_room_integration",
        ServiceToServiceSettings(api_url="http://receiver", local_token=SecretStr(token)),
    )

    async def workflow():
        integrations = utils.InternalIntegrationClients(transport=httpx.ASGITransport(app=music_room_client.app))
        monkeypatch.setattr(utils, "_internal_integration_clients", integrations)
        integrations.start(caller_accounts)
        try:
            user = ViewUser(
                id=998,
                email=registered_user["email"],
                innohassle_id="unrelated-local-schedule-user",
                music_room_hidden=False,
                sports_hidden=False,
                moodle_hidden=False,
                events_hidden=False,
                room_bookings_hidden=False,
                ai_calendar_hidden=False,
            )
            general = b"".join([chunk async for chunk in await utils.get_music_room_ics()])
            own = b"".join([chunk async for chunk in await utils.get_personal_music_room_ics(user)])
            public = Calendar.from_ical(general).walk("VEVENT")[0]
            personal = Calendar.from_ical(own).walk("VEVENT")[0]
            assert public["uid"] == personal["uid"]
            assert public["dtstart"] == personal["dtstart"]
            assert str(personal["summary"]) == "Music room"
        finally:
            await integrations.aclose()

    music_room_client.portal.call(workflow)


@pytest.mark.asyncio
async def test_bot_mutation_timeout_is_not_resent(caller_accounts):
    captured = []

    def boundary(request):
        captured.append(request)
        raise httpx.ReadTimeout("Unknown mutation outcome", request=request)

    api = MusicRoomApi(ServiceToServiceSettings(api_url="https://api.innohassle.ru/music-room/v0"))
    http = httpx.AsyncClient(transport=httpx.MockTransport(boundary))
    api.start(caller_accounts, http=http)
    try:
        with pytest.raises(TransportError, match="Unknown mutation outcome"):
            await api.set_user_status(1001, 1002, UserStatus.SENIOR)
        assert len(captured) == 1
    finally:
        await api.aclose()
