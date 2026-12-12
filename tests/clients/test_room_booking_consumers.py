"""Assistant's actual generated-client transport, including actorless BMP jobs."""

import datetime as dtm
import json

import httpx
import pytest
import respx
from pydantic import SecretStr

from src.clients.room_booking import BmpDeleteRequest, BmpExpectedPlacement, BmpRoomWindow, BmpUpdateRequest
from src.common_config import ServiceToServiceSettings
from src.schedule_assistant.modules.bookings.client import BookingClient


@pytest.mark.asyncio
async def test_assistant_all_machine_operations_reuse_process_credential_and_preserve_wire_contract(
    caller_accounts, make_service_token
):
    token = make_service_token("room-booking/s2s users", sub="assistant-process")
    caller_accounts.api_key = SecretStr(token)
    client = BookingClient(ServiceToServiceSettings(api_url="https://api.innohassle.ru/room-booking/v0"))
    client.start(caller_accounts)
    start = dtm.datetime(2027, 1, 4, 10, tzinfo=dtm.UTC)
    end = start + dtm.timedelta(hours=1)
    placement = {"room_id": "3.1", "start": start, "end": end}
    base = "https://api.innohassle.ru/room-booking/v0/s2s"
    with respx.mock(assert_all_called=True) as mock:
        rooms = mock.get(f"{base}/rooms/").respond(
            200, json=[{"id": "3.1", "title": "Room", "ru_title": "Комната", "short_name": "3.1"}]
        )
        bookings = mock.get(f"{base}/bookings/").respond(200, json=[])
        auto = mock.get(f"{base}/bmp/bookings").respond(200, json=[])
        create = mock.post(f"{base}/bmp/bookings").respond(200, json=[{"operation_id": "op-1", "booking_id": "auto-1"}])
        status = mock.post(f"{base}/bmp/bookings/status").respond(
            200, json=[{"booking_id": "auto-1", "exists": True, "room_response": "Tentative"}]
        )
        release = mock.post(f"{base}/bmp/bookings/released").respond(
            200, json=[{"room_id": "3.1", "start": start.isoformat(), "end": end.isoformat(), "released": False}]
        )
        update = mock.post(f"{base}/bmp/bookings/update").respond(200, json=[{"booking_id": "auto-1", "updated": True}])
        delete = mock.post(f"{base}/bmp/bookings/delete").respond(200, json=[{"booking_id": "auto-1", "deleted": True}])
        try:
            assert (await client.get_rooms())[0].id == "3.1"
            assert await client.get_all_bookings(start, end, room_ids=["3.1"]) == []
            assert await client.get_auto_bookings(start, end) == []
            assert (await client.create_bookings([{**placement, "operation_id": "op-1", "title": "Meeting"}]))[
                0
            ].booking_id == "auto-1"
            assert (await client.booking_status(["auto-1"]))[0].room_response == "Tentative"
            assert (await client.room_release([BmpRoomWindow(room_id="3.1", start=start, end=end)]))[
                0
            ].released is False
            change = BmpUpdateRequest(
                room_id="3.1",
                start=start,
                end=end,
                booking_id="auto-1",
                expected=BmpExpectedPlacement(room_id="3.1", start=start, end=end, participant_emails=[]),
                participant_emails=["invited@example.test"],
            )
            assert (await client.update_bookings([change]))[0].updated is True
            assert (await client.delete_bookings([BmpDeleteRequest(booking_id="auto-1")]))[0].deleted is True
            for call in mock.calls:
                request = call.request
                assert request.headers["authorization"] == f"Bearer {token}"
                assert "X-Innohassle-User-Id" not in request.headers
                assert "X-Telegram-User-Id" not in request.headers
                assert "actor_user_id" not in request.url.params
                assert request.extensions["timeout"]["read"] == pytest.approx(120.0)
            assert rooms.calls[0].request.url.params["include_red"] == "true"
            assert bookings.calls[0].request.url.params.get_list("room_ids") == ["3.1"]
            assert bookings.calls[0].request.url.params["include_red"] == "true"
            assert auto.calls[0].request.url.params["start"] == start.isoformat()
            assert json.loads(create.calls[0].request.content)[0]["operation_id"] == "op-1"
            assert json.loads(status.calls[0].request.content) == ["auto-1"]
            assert json.loads(release.calls[0].request.content)[0]["room_id"] == "3.1"
            changed = json.loads(update.calls[0].request.content)[0]
            assert changed["expected"]["participant_emails"] == []
            assert changed["participant_emails"] == ["invited@example.test"]
            assert json.loads(delete.calls[0].request.content)[0]["booking_id"] == "auto-1"
            replacement = make_service_token("room-booking/s2s users", sub="reloaded-process")
            caller_accounts.api_key = SecretStr(replacement)
            await client.get_rooms()
            assert rooms.calls[-1].request.headers["authorization"] == f"Bearer {replacement}"
        finally:
            await client.aclose()


@pytest.mark.asyncio
async def test_assistant_mutation_timeout_is_not_retried(make_service_token, caller_accounts):
    caller_accounts.api_key = SecretStr(make_service_token("room-booking/s2s"))
    client = BookingClient(ServiceToServiceSettings(api_url="https://api.innohassle.ru/room-booking/v0"))
    client.start(caller_accounts)
    from src.clients.room_booking import TransportError

    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("https://api.innohassle.ru/room-booking/v0/s2s/bmp/bookings/delete").mock(
            side_effect=httpx.ReadTimeout("uncertain outcome")
        )
        try:
            with pytest.raises(TransportError):
                await client.delete_bookings([BmpDeleteRequest(booking_id="auto-1")])
            assert route.call_count == 1
        finally:
            await client.aclose()
