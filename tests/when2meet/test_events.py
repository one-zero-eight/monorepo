import asyncio
import datetime as dtm
import json
from functools import partial
from typing import Any
from urllib.parse import quote

import httpx
import pytest
import respx
from beanie import PydanticObjectId
from fastapi import HTTPException
from fastapi.testclient import TestClient

from src.clients.room_booking import CreateBookingRequest, PatchBookingRequest
from src.when2meet.modules.events import events_repo, routes
from src.when2meet.modules.events.schemas import BookedRoom

ROOM_BOOKING_API_URL = "https://room-booking.test/api/v0"


def room_booking_local_token() -> str:
    integration = routes.settings.room_booking_integration
    assert integration is not None and integration.local_token is not None
    return integration.local_token.get_secret_value()


def _booking(room_id: str, start: str, end: str) -> dict:
    return {
        "id": f"booking-{room_id}-{start}",
        "room_id": room_id,
        "title": "Busy",
        "start": start,
        "end": end,
        "outlook_booking_id": None,
        "outlook_entry_id": "busy-1",
        "attendees": None,
    }


def _created_booking(room_id: str, outlook_booking_id: str = "booking-1") -> dict:
    return {
        "id": outlook_booking_id,
        "room_id": room_id,
        "title": "Room Search",
        "start": "2027-06-15T10:00:00Z",
        "end": "2027-06-15T11:00:00Z",
        "outlook_booking_id": outlook_booking_id,
        "outlook_entry_id": "entry-1",
        "attendees": None,
    }


def _create_booking_request(room_id: str) -> CreateBookingRequest:
    return CreateBookingRequest(
        room_id=room_id,
        title="Meeting",
        start=dtm.datetime(2027, 6, 15, 10, tzinfo=dtm.UTC),
        end=dtm.datetime(2027, 6, 15, 11, tzinfo=dtm.UTC),
        participant_emails=None,
    )


def _booking_url(outlook_booking_id: str) -> str:
    return f"{ROOM_BOOKING_API_URL}/s2s/bookings/{quote(outlook_booking_id, safe='')}"


def _book_meeting_room(
    when2meet_client: TestClient,
    user_headers: dict[str, str],
    *,
    name: str = "Booked Meeting",
    room_id: str = "3.2",
    outlook_booking_id: str = "booking/1",
) -> str:
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": name, "slots": ["2027-06-15T10:00:00Z", "2027-06-15T12:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )
    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/{room_id}/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking(room_id, outlook_booking_id=outlook_booking_id))
        )
        book_response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": room_id},
            headers=user_headers,
        )
    assert book_response.status_code == 200
    return event_id


def _event_without_booked_room(event: Any) -> Any:
    event.booked_room = None
    return event


def _patch_second_event_get(monkeypatch, first_event: Any, second_event: Any | None) -> None:
    calls = 0

    async def fake_get(_event_id: PydanticObjectId):
        nonlocal calls
        calls += 1
        return first_event if calls == 1 else second_event

    monkeypatch.setattr(routes.Event, "get", fake_get)


def test_room_booking_get_requires_config(when2meet_client: TestClient, monkeypatch):
    """Verify room-booking HTTP helper validates integration config."""
    monkeypatch.setattr(routes.settings, "room_booking_integration", None)
    portal = when2meet_client.portal
    assert portal is not None

    with pytest.raises(HTTPException) as exc_info:
        portal.call(routes._get_rooms)

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail == "Room Booking integration is not configured"


def test_room_booking_wrappers_isolate_actor_queries_with_one_process_credential(when2meet_client: TestClient):
    portal = when2meet_client.portal
    assert portal is not None
    calls: list[tuple[str, str]] = []

    async def respond(request: httpx.Request) -> httpx.Response:
        calls.append((request.headers["Authorization"], request.url.params["actor_user_id"]))
        await asyncio.sleep(0)
        assert request.extensions["timeout"]["read"] == pytest.approx(30.0)
        assert "X-Innohassle-User-Id" not in request.headers
        assert "X-Telegram-User-Id" not in request.headers
        return httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})

    async def check_for_actors() -> None:
        start = dtm.datetime(2027, 6, 15, 10, tzinfo=dtm.UTC)
        end = start + dtm.timedelta(hours=1)
        await asyncio.gather(
            *[
                routes._get_room_can_book("3.1", start, end, actor)
                for actor in ("507f1f77bcf86cd799439011", "507f1f77bcf86cd799439012")
            ]
        )

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.1/can-book").mock(side_effect=respond)
        portal.call(check_for_actors)

    expected = f"Bearer {room_booking_local_token()}"
    assert sorted(calls) == [(expected, "507f1f77bcf86cd799439011"), (expected, "507f1f77bcf86cd799439012")]


def test_room_booking_transport_reopens_after_lifespan_shutdown(when2meet_client: TestClient):
    portal = when2meet_client.portal
    assert portal is not None

    async def get_rooms_across_lifespans() -> None:
        first_transport = routes.room_booking_transport._client
        assert await routes._get_rooms() == []
        assert routes.room_booking_transport._client is first_transport
        await routes.room_booking_transport.aclose()
        assert first_transport is not None and first_transport.is_closed
        routes.room_booking_transport.start(when2meet_client.app.state.inh_accounts)
        assert await routes._get_rooms() == []
        assert routes.room_booking_transport._client is not first_transport
        assert routes.room_booking_transport._client is not None and not routes.room_booking_transport._client.is_closed

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/rooms/").mock(return_value=httpx.Response(200, json=[]))
        portal.call(get_rooms_across_lifespans)


def test_room_booking_get_network_failure_returns_bad_gateway(when2meet_client: TestClient):
    """Verify room-booking network errors are hidden behind a stable API error."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/rooms/").mock(side_effect=httpx.ConnectError("boom"))

        with pytest.raises(HTTPException) as exc_info:
            portal.call(routes._get_rooms)

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Failed to call Room Booking API"


@pytest.mark.parametrize("response_body", [b"<html>not json</html>", b"[{}]"])
def test_room_booking_get_invalid_json_returns_bad_gateway(when2meet_client: TestClient, response_body: bytes):
    """Verify invalid room-booking JSON responses are treated as upstream failures."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/rooms/").mock(
            return_value=httpx.Response(200, content=response_body)
        )

        with pytest.raises(HTTPException) as exc_info:
            portal.call(routes._get_rooms)

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Room Booking API returned an invalid response"


def test_room_booking_post_forwards_client_errors(when2meet_client: TestClient):
    """Verify book-room preserves room-booking client error details."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(403, json={"detail": "No access"})
        )

        with pytest.raises(HTTPException) as exc_info:
            portal.call(routes._room_booking_post, _create_booking_request("3.2"), "507f1f77bcf86cd799439011")

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "No access"


def test_room_booking_post_forwards_json_client_error_without_detail(when2meet_client: TestClient):
    """Verify JSON room-booking errors without detail are still forwarded."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(400, json=["bad request"])
        )

        with pytest.raises(HTTPException) as exc_info:
            portal.call(routes._room_booking_post, _create_booking_request("3.2"), "507f1f77bcf86cd799439011")

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == ["bad request"]


def test_room_booking_post_forwards_non_json_client_error(when2meet_client: TestClient):
    """Verify non-JSON room-booking client errors keep a stable detail."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(404, content=b"not json")
        )

        with pytest.raises(HTTPException) as exc_info:
            portal.call(routes._room_booking_post, _create_booking_request("missing"), "507f1f77bcf86cd799439011")

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Room Booking API returned an error"


def test_room_booking_post_upstream_error_returns_bad_gateway(when2meet_client: TestClient):
    """Verify unexpected room-booking POST errors are hidden behind 502."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(return_value=httpx.Response(503))

        with pytest.raises(HTTPException) as exc_info:
            portal.call(routes._room_booking_post, _create_booking_request("3.2"), "507f1f77bcf86cd799439011")

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Room Booking API returned an error"


def test_room_booking_post_network_failure_returns_bad_gateway(when2meet_client: TestClient):
    """Verify room-booking POST network errors are hidden behind a stable API error."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(side_effect=httpx.ConnectError("boom"))

        with pytest.raises(HTTPException) as exc_info:
            portal.call(routes._room_booking_post, _create_booking_request("3.2"), "507f1f77bcf86cd799439011")

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Failed to call Room Booking API"


def test_room_booking_mutation_timeout_is_not_retried(when2meet_client: TestClient):
    portal = when2meet_client.portal
    assert portal is not None
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            side_effect=httpx.ReadTimeout("outcome unknown")
        )
        with pytest.raises(HTTPException) as error:
            portal.call(routes._room_booking_post, _create_booking_request("3.1"), "507f1f77bcf86cd799439011")
        assert error.value.status_code == 502
        assert route.call_count == 1


def test_room_booking_patch_forwards_client_errors(when2meet_client: TestClient):
    """Verify room-booking PATCH preserves client error details."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.patch(f"{ROOM_BOOKING_API_URL}/s2s/bookings/booking-1").mock(
            return_value=httpx.Response(403, json={"detail": "No access"})
        )

        with pytest.raises(HTTPException) as exc_info:
            portal.call(
                routes._room_booking_patch,
                "booking-1",
                PatchBookingRequest(title="New", start=None, end=None),
                "507f1f77bcf86cd799439011",
            )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "No access"


def test_room_booking_patch_upstream_error_returns_bad_gateway(when2meet_client: TestClient):
    """Verify unexpected room-booking PATCH errors are hidden behind 502."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.patch(f"{ROOM_BOOKING_API_URL}/s2s/bookings/booking-1").mock(return_value=httpx.Response(503))

        with pytest.raises(HTTPException) as exc_info:
            portal.call(
                routes._room_booking_patch,
                "booking-1",
                PatchBookingRequest(title="New", start=None, end=None),
                "507f1f77bcf86cd799439011",
            )

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Room Booking API returned an error"


def test_room_booking_patch_network_failure_returns_bad_gateway(when2meet_client: TestClient):
    """Verify room-booking PATCH network errors are hidden behind a stable API error."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.patch(f"{ROOM_BOOKING_API_URL}/s2s/bookings/booking-1").mock(side_effect=httpx.ConnectError("boom"))

        with pytest.raises(HTTPException) as exc_info:
            portal.call(
                routes._room_booking_patch,
                "booking-1",
                PatchBookingRequest(title="New", start=None, end=None),
                "507f1f77bcf86cd799439011",
            )

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Failed to call Room Booking API"


def test_room_booking_delete_forwards_client_errors(when2meet_client: TestClient):
    """Verify room-booking DELETE preserves client error details."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.delete(f"{ROOM_BOOKING_API_URL}/s2s/bookings/booking-1").mock(
            return_value=httpx.Response(404, json={"detail": "Missing"})
        )

        with pytest.raises(HTTPException) as exc_info:
            portal.call(routes._room_booking_delete, "booking-1", "507f1f77bcf86cd799439011")

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Missing"


def test_room_booking_delete_upstream_error_returns_bad_gateway(when2meet_client: TestClient):
    """Verify unexpected room-booking DELETE errors are hidden behind 502."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.delete(f"{ROOM_BOOKING_API_URL}/s2s/bookings/booking-1").mock(return_value=httpx.Response(503))

        with pytest.raises(HTTPException) as exc_info:
            portal.call(routes._room_booking_delete, "booking-1", "507f1f77bcf86cd799439011")

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Room Booking API returned an error"


def test_room_booking_delete_network_failure_returns_bad_gateway(when2meet_client: TestClient):
    """Verify room-booking DELETE network errors are hidden behind a stable API error."""
    portal = when2meet_client.portal
    assert portal is not None

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.delete(f"{ROOM_BOOKING_API_URL}/s2s/bookings/booking-1").mock(side_effect=httpx.ConnectError("boom"))

        with pytest.raises(HTTPException) as exc_info:
            portal.call(routes._room_booking_delete, "booking-1", "507f1f77bcf86cd799439011")

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "Failed to call Room Booking API"


def test_create_event_with_auth(when2meet_client: TestClient, user_headers):
    """Verify event creation with ownership link."""
    event_data = {
        "name": "Auth Meeting",
        "slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z"],
    }
    response = when2meet_client.post("/api/v0/meetings", json=event_data, headers=user_headers)
    assert response.status_code == 201
    data = response.json()
    assert data["owner_id"] == "507f1f77bcf86cd799439011"


def test_create_event_exposes_archive_deadline_from_latest_slot(when2meet_client: TestClient, user_headers):
    response = when2meet_client.post(
        "/api/v0/meetings",
        json={
            "name": "Future Meeting",
            "slots": ["2027-06-15T10:00:00Z", "2027-06-15T12:00:00Z"],
        },
        headers=user_headers,
    )

    assert response.status_code == 201
    assert response.json()["archive_after"] == "2027-06-15T12:30:00Z"
    assert response.json()["is_archived"] is False
    assert response.json()["archived_at"] is None


def test_update_event_recalculates_archive_deadline(when2meet_client: TestClient, user_headers):
    create_response = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Deadline Update", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_response.json()["id"]

    selected_response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-07-01T14:00:00Z", "end": "2027-07-01T15:30:00Z"}},
        headers=user_headers,
    )
    assert selected_response.status_code == 200
    assert selected_response.json()["archive_after"] == "2027-07-01T15:30:00Z"

    slots_response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"slots": ["2027-08-01T18:00:00Z"]},
        headers=user_headers,
    )
    assert slots_response.status_code == 200
    assert slots_response.json()["archive_after"] == "2027-07-01T15:30:00Z"

    cleared_response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": None},
        headers=user_headers,
    )
    assert cleared_response.status_code == 200
    assert cleared_response.json()["archive_after"] == "2027-08-01T18:30:00Z"


def test_get_event(when2meet_client: TestClient, user_headers):
    """Verify loading event details."""
    event_data = {"name": "Load Test", "slots": ["2027-06-15T10:00:00Z"]}
    create_response = when2meet_client.post("/api/v0/meetings", json=event_data, headers=user_headers)
    event_id = create_response.json()["id"]

    response = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=user_headers)
    assert response.status_code == 200
    assert response.json()["name"] == "Load Test"


def test_get_event_by_slug(when2meet_client: TestClient, user_headers):
    """Verify loading event details by short slug."""
    event_data = {"name": "Slug Load Test", "slots": ["2027-06-15T10:00:00Z"]}
    create_response = when2meet_client.post("/api/v0/meetings", json=event_data, headers=user_headers)
    slug = create_response.json()["slug"]

    response = when2meet_client.get(f"/api/v0/meetings/{slug}", headers=user_headers)
    assert response.status_code == 200
    assert response.json()["name"] == "Slug Load Test"
    assert response.json()["slug"] == slug


def test_events_repo_read_returns_event_by_id(when2meet_client: TestClient, user_headers):
    """Verify repository read returns an existing event."""
    event_data = {"name": "Repo Read Test", "slots": ["2027-06-15T10:00:00Z"]}
    create_response = when2meet_client.post("/api/v0/meetings", json=event_data, headers=user_headers)
    event_id = PydanticObjectId(create_response.json()["id"])

    portal = when2meet_client.portal
    assert portal is not None

    event = portal.call(events_repo.read, event_id)

    assert event is not None
    assert event.name == "Repo Read Test"


def test_get_event_not_found(when2meet_client: TestClient, user_headers):
    """Verify unknown event references return the public 404 contract."""
    response = when2meet_client.get("/api/v0/meetings/missing-event", headers=user_headers)

    assert response.status_code == 404
    assert response.json()["detail"] == "Meeting not found"


def test_get_my_events(when2meet_client: TestClient, user_headers, auth_header_factory):
    """Verify filtering events owned by the user."""
    when2meet_client.post(
        "/api/v0/meetings", json={"name": "My Meeting", "slots": ["2027-06-15T10:00:00Z"]}, headers=user_headers
    )

    other_headers = auth_header_factory("507f1f77bcf86cd799439057", "other@example.com")
    when2meet_client.post(
        "/api/v0/meetings", json={"name": "Other Meeting", "slots": ["2027-06-15T10:00:00Z"]}, headers=other_headers
    )

    response = when2meet_client.get("/api/v0/meetings/", headers=user_headers)
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["name"] == "My Meeting"
    assert "slug" in data[0]
    assert "participants_count" in data[0]


def test_get_my_events_filters_active_and_archived(when2meet_client: TestClient, user_headers):
    when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Active Meeting", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Archived Meeting", "slots": ["2020-06-15T10:00:00Z"]},
        headers=user_headers,
    )

    active_response = when2meet_client.get("/api/v0/meetings/", headers=user_headers)
    archived_response = when2meet_client.get("/api/v0/meetings/?status=archived", headers=user_headers)

    assert [meeting["name"] for meeting in active_response.json()] == ["Active Meeting"]
    assert [meeting["name"] for meeting in archived_response.json()] == ["Archived Meeting"]


def test_get_my_events_rejects_unknown_status(when2meet_client: TestClient, user_headers):
    response = when2meet_client.get("/api/v0/meetings/?status=unknown", headers=user_headers)

    assert response.status_code == 422


def test_events_mine_removed(when2meet_client: TestClient, user_headers):
    """Verify legacy owned events endpoint is removed."""
    response = when2meet_client.get("/api/v0/meetings/mine", headers=user_headers)
    assert response.status_code == 404


def test_get_participating_events(when2meet_client: TestClient, user_headers, auth_header_factory):
    """Verify filtering events where user is a participant but not owner."""
    other_headers = auth_header_factory("507f1f77bcf86cd799439057", "other@example.com")

    create_resp = when2meet_client.post(
        "/api/v0/meetings", json={"name": "Other's Meeting", "slots": ["2027-06-15T10:00:00Z"]}, headers=other_headers
    )
    event_id = create_resp.json()["id"]

    when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )

    response = when2meet_client.get("/api/v0/meetings/participating", headers=user_headers)
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["name"] == "Other's Meeting"


def test_get_participating_events_filters_active_and_archived(
    when2meet_client: TestClient,
    user_headers,
    auth_header_factory,
):
    owner_headers = auth_header_factory("507f1f77bcf86cd799439057", "other@example.com")
    for name in ["Active Participation", "Archived Participation"]:
        slot = "2027-06-15T10:00:00Z"
        create_response = when2meet_client.post(
            "/api/v0/meetings",
            json={"name": name, "slots": [slot]},
            headers=owner_headers,
        )
        when2meet_client.put(
            f"/api/v0/meetings/{create_response.json()['id']}/participants",
            json={"availability": [slot]},
            headers=user_headers,
        )
        if name == "Archived Participation":
            when2meet_client.post(
                f"/api/v0/meetings/{create_response.json()['id']}/archive",
                headers=owner_headers,
            )

    active_response = when2meet_client.get("/api/v0/meetings/participating", headers=user_headers)
    archived_response = when2meet_client.get(
        "/api/v0/meetings/participating?status=archived",
        headers=user_headers,
    )

    assert [meeting["name"] for meeting in active_response.json()] == ["Active Participation"]
    assert [meeting["name"] for meeting in archived_response.json()] == ["Archived Participation"]


def test_patch_event_owner(when2meet_client: TestClient, user_headers, auth_header_factory):
    """Verify partial updates restricted to owner."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings", json={"name": "Initial Name", "slots": ["2027-06-15T10:00:00Z"]}, headers=user_headers
    )
    event_id = create_resp.json()["id"]

    patch_resp = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}", json={"name": "Updated Name"}, headers=user_headers
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["name"] == "Updated Name"

    other_headers = auth_header_factory("507f1f77bcf86cd799439057", "other@example.com")
    patch_resp = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}", json={"name": "Hacker Name"}, headers=other_headers
    )
    assert patch_resp.status_code == 403


def test_owner_manually_archives_meeting(when2meet_client: TestClient, user_headers):
    create_response = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Archive Manually", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_response.json()["id"]

    archive_response = when2meet_client.post(f"/api/v0/meetings/{event_id}/archive", headers=user_headers)

    assert archive_response.status_code == 200
    assert archive_response.json()["is_archived"] is True
    assert archive_response.json()["archived_at"] is not None
    assert when2meet_client.get("/api/v0/meetings/", headers=user_headers).json() == []
    archived_meetings = when2meet_client.get(
        "/api/v0/meetings/?status=archived",
        headers=user_headers,
    ).json()
    assert [meeting["id"] for meeting in archived_meetings] == [event_id]


def test_manual_archive_is_idempotent(when2meet_client: TestClient, user_headers):
    create_response = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Archive Once", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_response.json()["id"]

    first_response = when2meet_client.post(f"/api/v0/meetings/{event_id}/archive", headers=user_headers)
    second_response = when2meet_client.post(f"/api/v0/meetings/{event_id}/archive", headers=user_headers)

    assert second_response.status_code == 200
    assert second_response.json()["archived_at"] == first_response.json()["archived_at"]


def test_manual_archive_requires_owner(when2meet_client: TestClient, user_headers, auth_header_factory):
    create_response = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Owner Archive", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    other_headers = auth_header_factory("507f1f77bcf86cd799439057", "other@example.com")

    response = when2meet_client.post(
        f"/api/v0/meetings/{create_response.json()['id']}/archive",
        headers=other_headers,
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "Only the owner can archive the meeting"


def test_manual_archive_meeting_not_found(when2meet_client: TestClient, user_headers):
    response = when2meet_client.post("/api/v0/meetings/missing-event/archive", headers=user_headers)

    assert response.status_code == 404


def test_manual_archive_does_not_override_automatic_archive(when2meet_client: TestClient, user_headers):
    create_response = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Already Finished", "slots": ["2020-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_response.json()["id"]
    automatic_archived_at = create_response.json()["archive_after"]

    response = when2meet_client.post(f"/api/v0/meetings/{event_id}/archive", headers=user_headers)

    assert response.status_code == 200
    assert response.json()["archived_at"] == automatic_archived_at
    portal = when2meet_client.portal
    assert portal is not None
    stored_event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert stored_event is not None
    assert stored_event.manually_archived_at is None


def test_manual_archive_preserves_booked_room(when2meet_client: TestClient, user_headers):
    create_response = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Archive With Room", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_response.json()["id"]
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    event.booked_room = BookedRoom(room_id="3.2", outlook_booking_id="booking-1", outlook_entry_id="entry-1")
    portal.call(event.save)

    response = when2meet_client.post(f"/api/v0/meetings/{event_id}/archive", headers=user_headers)

    assert response.status_code == 200
    assert response.json()["booked_room"] == {
        "room_id": "3.2",
        "outlook_booking_id": "booking-1",
        "outlook_entry_id": "entry-1",
    }


def test_manually_archived_meeting_is_read_only(when2meet_client: TestClient, user_headers):
    create_response = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Read Only", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_response.json()["id"]
    when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )

    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    event.booked_room = BookedRoom(room_id="3.2", outlook_booking_id="booking-1", outlook_entry_id="entry-1")
    portal.call(event.save)
    when2meet_client.post(f"/api/v0/meetings/{event_id}/archive", headers=user_headers)

    responses = [
        when2meet_client.patch(
            f"/api/v0/meetings/{event_id}",
            json={"name": "Changed"},
            headers=user_headers,
        ),
        when2meet_client.put(
            f"/api/v0/meetings/{event_id}/participants",
            json={"availability": []},
            headers=user_headers,
        ),
        when2meet_client.delete(
            f"/api/v0/meetings/{event_id}/participants/507f1f77bcf86cd799439011",
            headers=user_headers,
        ),
        when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.3"},
            headers=user_headers,
        ),
        when2meet_client.patch(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.3"},
            headers=user_headers,
        ),
        when2meet_client.delete(
            f"/api/v0/meetings/{event_id}/book-room",
            headers=user_headers,
        ),
    ]

    for response in responses:
        assert response.status_code == 409
        assert response.json()["detail"] == "Archived meeting cannot be modified"


def test_automatically_archived_meeting_is_read_only(when2meet_client: TestClient, user_headers):
    create_response = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Finished", "slots": ["2020-06-15T10:00:00Z"]},
        headers=user_headers,
    )

    response = when2meet_client.patch(
        f"/api/v0/meetings/{create_response.json()['id']}",
        json={"name": "Changed"},
        headers=user_headers,
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Archived meeting cannot be modified"


def test_archived_meeting_can_be_read_and_deleted(when2meet_client: TestClient, user_headers):
    create_response = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Readable Archive", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_response.json()["id"]
    when2meet_client.post(f"/api/v0/meetings/{event_id}/archive", headers=user_headers)

    get_response = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=user_headers)
    delete_response = when2meet_client.delete(f"/api/v0/meetings/{event_id}", headers=user_headers)

    assert get_response.status_code == 200
    assert get_response.json()["is_archived"] is True
    assert delete_response.status_code == 204


def test_owner_selects_meeting_time_visible_to_participants(
    when2meet_client: TestClient,
    user_headers,
    auth_header_factory,
):
    """Verify owner can store final meeting time and participants can read it."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Decision Time", "slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    selected_time = {"start": "2027-06-15T10:00:00.123Z", "end": "2027-06-15T11:00:00Z"}

    patch_resp = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": selected_time},
        headers=user_headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["selected_time"] == {
        "start": "2027-06-15T10:00:00Z",
        "end": "2027-06-15T11:00:00Z",
    }

    other_headers = auth_header_factory("507f1f77bcf86cd799439058", "participant@example.com")
    get_resp = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=other_headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["selected_time"] == {
        "start": "2027-06-15T10:00:00Z",
        "end": "2027-06-15T11:00:00Z",
    }

    summary_resp = when2meet_client.get("/api/v0/meetings/", headers=user_headers)
    assert summary_resp.status_code == 200
    assert summary_resp.json()[0]["selected_time"] == {
        "start": "2027-06-15T10:00:00Z",
        "end": "2027-06-15T11:00:00Z",
    }


def test_non_owner_cannot_select_meeting_time(when2meet_client: TestClient, user_headers, auth_header_factory):
    """Verify selected meeting time is owner-controlled metadata."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Owner Time", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    other_headers = auth_header_factory("507f1f77bcf86cd799439057", "other@example.com")

    patch_resp = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=other_headers,
    )

    assert patch_resp.status_code == 403


def test_selected_meeting_time_requires_end_after_start(when2meet_client: TestClient, user_headers):
    """Verify invalid selected meeting intervals are rejected."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Invalid Time", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    patch_resp = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T11:00:00Z", "end": "2027-06-15T10:00:00Z"}},
        headers=user_headers,
    )

    assert patch_resp.status_code == 422


def test_available_rooms_requires_selected_meeting_time(when2meet_client: TestClient, user_headers):
    """Verify available rooms cannot be requested before meeting time is selected."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "No Time Rooms", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    response = when2meet_client.get(f"/api/v0/meetings/{event_id}/available-rooms", headers=user_headers)

    assert response.status_code == 400
    assert response.json()["detail"] == "Selected meeting time is not set"


def test_non_owner_cannot_use_service_room_operations(when2meet_client, user_headers, auth_header_factory):
    created = when2meet_client.post(
        "/api/v0/meetings/", json={"name": "Owned", "slots": ["2027-06-15T10:00:00Z"]}, headers=user_headers
    ).json()
    other = auth_header_factory("507f1f77bcf86cd799439012", "guard-other@innopolis.university")
    with respx.mock(assert_all_called=False) as mock:
        upstream = mock.route(host="room-booking.test").respond(500)
        availability = when2meet_client.get(f"/api/v0/meetings/{created['id']}/available-rooms", headers=other)
        booking = when2meet_client.post(
            f"/api/v0/meetings/{created['id']}/book-room",
            headers=other,
            json={"room_id": "3.1", "actor_user_id": created["owner_id"]},
        )
        assert availability.status_code == 403
        assert booking.status_code == 422  # Actor is not a caller-controlled request body field.
        denied = when2meet_client.post(
            f"/api/v0/meetings/{created['id']}/book-room", headers=other, json={"room_id": "3.1"}
        )
        assert denied.status_code == 403
        assert upstream.call_count == 0


def test_available_rooms_returns_only_rooms_free_for_full_selected_time(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify rooms with overlapping bookings are excluded from availability."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Room Search", "slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    selected_time = {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}
    when2meet_client.patch(f"/api/v0/meetings/{event_id}", json={"selected_time": selected_time}, headers=user_headers)

    with respx.mock(assert_all_called=True) as respx_mock:
        rooms_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/rooms/").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "id": "3.1",
                        "title": "Meeting Room 3.1",
                        "ru_title": "Переговорка 3.1",
                        "short_name": "3.1",
                        "capacity": 8,
                    },
                    {
                        "id": "3.2",
                        "title": "Meeting Room 3.2",
                        "ru_title": "Переговорка 3.2",
                        "short_name": "3.2",
                        "capacity": 12,
                    },
                    {
                        "id": "3.3",
                        "title": "Meeting Room 3.3",
                        "ru_title": "Переговорка 3.3",
                        "short_name": "3.3",
                        "capacity": 10,
                    },
                    {
                        "id": "107",
                        "title": "Red Room 107",
                        "ru_title": "Красная комната 107",
                        "short_name": "107",
                        "capacity": 40,
                    },
                ],
            )
        )
        bookings_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(
                200,
                json=[
                    _booking("3.1", "2027-06-15T10:30:00Z", "2027-06-15T11:30:00Z"),
                    _booking("3.2", "2027-06-15T09:00:00Z", "2027-06-15T10:00:00Z"),
                ],
            )
        )
        can_book_3_1_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.1/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        can_book_3_2_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        can_book_3_3_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.3/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": False, "reason_why_cannot": "No access"})
        )
        can_book_107_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/107/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )

        response = when2meet_client.get(f"/api/v0/meetings/{event_id}/available-rooms", headers=user_headers)
        request_paths = [call.request.url.path for call in respx_mock.calls]

    assert rooms_route.calls.last is not None
    assert rooms_route.calls.last.request.headers["Authorization"] == f"Bearer {room_booking_local_token()}"
    assert rooms_route.calls.last.request.url.params["include_red"] == "true"

    assert bookings_route.calls.last is not None
    bookings_request = bookings_route.calls.last.request
    assert bookings_request.headers["Authorization"] == f"Bearer {room_booking_local_token()}"
    assert bookings_request.url.params.get_list("room_ids") == ["3.1", "3.2", "107"]
    assert bookings_request.url.params["start"] == "2027-06-15T10:00:00+00:00"
    assert bookings_request.url.params["end"] == "2027-06-15T11:00:00+00:00"

    for route in (can_book_3_1_route, can_book_3_2_route, can_book_3_3_route, can_book_107_route):
        assert route.calls.last is not None
        can_book_request = route.calls.last.request
        assert can_book_request.headers["Authorization"] == f"Bearer {room_booking_local_token()}"
        assert can_book_request.url.params["start"] == "2027-06-15T10:00:00+00:00"
        assert can_book_request.url.params["end"] == "2027-06-15T11:00:00+00:00"

    bookings_call_index = request_paths.index("/api/v0/s2s/bookings/")
    assert all(
        request_paths.index(f"/api/v0/s2s/room/{room_id}/can-book") < bookings_call_index
        for room_id in ("3.1", "3.2", "3.3", "107")
    )

    assert response.status_code == 200
    room_by_id = {room["id"]: room for room in response.json()}
    assert "3.1" not in room_by_id
    assert room_by_id["3.2"] == {
        "id": "3.2",
        "name": "Meeting Room 3.2",
        "capacity": 12,
        "location": "3.2",
    }
    assert "3.3" not in room_by_id
    assert room_by_id["107"] == {
        "id": "107",
        "name": "Red Room 107",
        "capacity": 40,
        "location": "107",
    }


def test_available_rooms_forwards_selected_time_timezone_to_room_booking(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify room availability forwards the selected time offset without guessing from meeting timezone."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={
            "name": "Moscow Room Search",
            "slots": ["2027-06-15T10:00:00Z"],
            "timezone": "UTC",
        },
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    selected_time = {"start": "2027-06-15T10:00:00+03:00", "end": "2027-06-15T11:00:00+03:00"}
    when2meet_client.patch(f"/api/v0/meetings/{event_id}", json={"selected_time": selected_time}, headers=user_headers)

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/rooms/").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "id": "3.2",
                        "title": "Meeting Room 3.2",
                        "ru_title": "Переговорка 3.2",
                        "short_name": "3.2",
                        "capacity": 12,
                    }
                ],
            )
        )
        bookings_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=[])
        )
        can_book_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        response = when2meet_client.get(f"/api/v0/meetings/{event_id}/available-rooms", headers=user_headers)

    assert response.status_code == 200
    assert bookings_route.calls.last is not None
    assert bookings_route.calls.last.request.url.params["start"] == "2027-06-15T10:00:00+03:00"
    assert bookings_route.calls.last.request.url.params["end"] == "2027-06-15T11:00:00+03:00"
    assert can_book_route.calls.last is not None
    assert can_book_route.calls.last.request.url.params["start"] == "2027-06-15T10:00:00+03:00"
    assert can_book_route.calls.last.request.url.params["end"] == "2027-06-15T11:00:00+03:00"


def test_available_rooms_excludes_rooms_with_can_book_errors(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify one unavailable room does not break availability for healthy rooms."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Partial Room Search", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/rooms/").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "id": "3.1",
                        "title": "Meeting Room 3.1",
                        "ru_title": "Переговорка 3.1",
                        "short_name": "3.1",
                        "capacity": 8,
                    },
                    {
                        "id": "3.2",
                        "title": "Meeting Room 3.2",
                        "ru_title": "Переговорка 3.2",
                        "short_name": "3.2",
                        "capacity": 12,
                    },
                    {
                        "id": "3.3",
                        "title": "Meeting Room 3.3",
                        "ru_title": "Переговорка 3.3",
                        "short_name": "3.3",
                        "capacity": 10,
                    },
                ],
            )
        )
        bookings_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=[])
        )
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.1/can-book").mock(return_value=httpx.Response(502))
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(return_value=httpx.Response(503))
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.3/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )

        response = when2meet_client.get(f"/api/v0/meetings/{event_id}/available-rooms", headers=user_headers)

    assert response.status_code == 200
    assert response.json() == [{"id": "3.3", "name": "Meeting Room 3.3", "capacity": 10, "location": "3.3"}]
    assert len(bookings_route.calls) == 1
    assert bookings_route.calls.last.request.url.params.get_list("room_ids") == ["3.3"]


def test_available_rooms_returns_bad_gateway_when_all_can_book_requests_fail(
    when2meet_client: TestClient,
    user_headers,
):
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Permission Failure", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )

    with respx.mock(assert_all_called=False) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/rooms/").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "id": "3.1",
                        "title": "Meeting Room 3.1",
                        "ru_title": "Переговорка 3.1",
                        "short_name": "3.1",
                        "capacity": 8,
                    },
                    {
                        "id": "3.2",
                        "title": "Meeting Room 3.2",
                        "ru_title": "Переговорка 3.2",
                        "short_name": "3.2",
                        "capacity": 12,
                    },
                ],
            )
        )
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.1/can-book").mock(return_value=httpx.Response(502))
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(return_value=httpx.Response(503))
        bookings_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=[])
        )

        response = when2meet_client.get(f"/api/v0/meetings/{event_id}/available-rooms", headers=user_headers)

    assert response.status_code == 502
    assert response.json()["detail"] == "Room Booking API returned an error"
    assert bookings_route.called is False


def test_available_rooms_skips_bookings_request_when_no_rooms_are_bookable(
    when2meet_client: TestClient,
    user_headers,
):
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "No Bookable Rooms", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )

    with respx.mock(assert_all_called=False) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/rooms/").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "id": "3.1",
                        "title": "Meeting Room 3.1",
                        "ru_title": "Переговорка 3.1",
                        "short_name": "3.1",
                        "capacity": 8,
                    }
                ],
            )
        )
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.1/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": False, "reason_why_cannot": "No access"})
        )
        bookings_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=[])
        )

        response = when2meet_client.get(f"/api/v0/meetings/{event_id}/available-rooms", headers=user_headers)

    assert response.status_code == 200
    assert response.json() == []
    assert bookings_route.called is False


def test_available_rooms_returns_bad_gateway_when_room_booking_fails(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify room-booking upstream errors are hidden behind a stable API error."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Room Search Failure", "slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    selected_time = {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}
    when2meet_client.patch(f"/api/v0/meetings/{event_id}", json={"selected_time": selected_time}, headers=user_headers)

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/rooms/").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "id": "3.1",
                        "title": "Meeting Room 3.1",
                        "ru_title": "Переговорка 3.1",
                        "short_name": "3.1",
                        "capacity": 8,
                    }
                ],
            )
        )
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.1/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        bookings_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(return_value=httpx.Response(502))
        response = when2meet_client.get(f"/api/v0/meetings/{event_id}/available-rooms", headers=user_headers)

    assert response.status_code == 502
    assert response.json()["detail"] == "Room Booking API returned an error"
    assert len(bookings_route.calls) == 1


def test_owner_books_room_for_selected_meeting_time(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify owner can book a room and the meeting stores the booking reference."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Room Search", "slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    selected_time = {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}
    when2meet_client.patch(f"/api/v0/meetings/{event_id}", json={"selected_time": selected_time}, headers=user_headers)

    with respx.mock(assert_all_called=True) as respx_mock:
        can_book_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        booking_route = respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2"))
        )

        response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )

    assert can_book_route.calls.last is not None
    can_book_request = can_book_route.calls.last.request
    assert can_book_request.headers["Authorization"] == f"Bearer {room_booking_local_token()}"
    assert can_book_request.url.params["start"] == "2027-06-15T10:00:00+00:00"
    assert can_book_request.url.params["end"] == "2027-06-15T11:00:00+00:00"

    assert booking_route.calls.last is not None
    booking_request = booking_route.calls.last.request
    assert booking_request.headers["Authorization"] == f"Bearer {room_booking_local_token()}"
    booking_payload = json.loads(booking_request.content)
    assert booking_payload == {
        "room_id": "3.2",
        "title": "Room Search",
        "start": "2027-06-15T10:00:00Z",
        "end": "2027-06-15T11:00:00Z",
        "participant_emails": None,
        "recurrence": None,
        "categories": ["When2Meet"],
        "description": "Booked for When2Meet meeting",
    }

    assert response.status_code == 200
    assert response.json()["booked_room"] == {
        "room_id": "3.2",
        "outlook_booking_id": "booking-1",
        "outlook_entry_id": "entry-1",
    }

    get_response = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=user_headers)
    assert get_response.status_code == 200
    assert get_response.json()["booked_room"] == response.json()["booked_room"]


def test_book_room_forwards_selected_time_timezone_to_room_booking(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify room booking forwards the selected time offset without guessing from meeting timezone."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={
            "name": "Moscow Room Booking",
            "slots": ["2027-06-15T10:00:00Z"],
            "timezone": "UTC",
        },
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    selected_time = {"start": "2027-06-15T10:00:00+03:00", "end": "2027-06-15T11:00:00+03:00"}
    when2meet_client.patch(f"/api/v0/meetings/{event_id}", json={"selected_time": selected_time}, headers=user_headers)

    with respx.mock(assert_all_called=True) as respx_mock:
        can_book_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        booking_route = respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2"))
        )
        response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )

    assert response.status_code == 200
    assert can_book_route.calls.last is not None
    assert can_book_route.calls.last.request.url.params["start"] == "2027-06-15T10:00:00+03:00"
    assert can_book_route.calls.last.request.url.params["end"] == "2027-06-15T11:00:00+03:00"

    assert booking_route.calls.last is not None
    booking_payload = json.loads(booking_route.calls.last.request.content)
    assert booking_payload["start"] == "2027-06-15T10:00:00+03:00"
    assert booking_payload["end"] == "2027-06-15T11:00:00+03:00"


def test_book_room_forwards_custom_title_to_room_booking(when2meet_client: TestClient, user_headers):
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Meeting Name", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        booking_route = respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2"))
        )
        response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2", "title": "  Custom booking title  "},
            headers=user_headers,
        )

    assert response.status_code == 200
    assert booking_route.calls.last is not None
    assert json.loads(booking_route.calls.last.request.content)["title"] == "Custom booking title"


@pytest.mark.parametrize("title", ["", "   "])
def test_book_room_rejects_empty_title(when2meet_client: TestClient, user_headers, title):
    response = when2meet_client.post(
        "/api/v0/meetings/missing-event/book-room",
        json={"room_id": "3.2", "title": title},
        headers=user_headers,
    )

    assert response.status_code == 422
    assert "Booking title must not be empty" in response.json()["detail"][0]["msg"]


def test_non_owner_cannot_book_room_for_meeting(
    when2meet_client: TestClient,
    user_headers,
    auth_header_factory,
):
    """Verify room booking is restricted to the meeting owner."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Owner Books", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )
    other_headers = auth_header_factory("507f1f77bcf86cd799439057", "other@example.com")

    response = when2meet_client.post(
        f"/api/v0/meetings/{event_id}/book-room",
        json={"room_id": "3.2"},
        headers=other_headers,
    )

    assert response.status_code == 403


def test_book_room_requires_selected_meeting_time(when2meet_client: TestClient, user_headers):
    """Verify room booking cannot happen before the meeting time is selected."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "No Time Booking", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    response = when2meet_client.post(
        f"/api/v0/meetings/{event_id}/book-room",
        json={"room_id": "3.2"},
        headers=user_headers,
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Selected meeting time is not set"


def test_book_room_helper_requires_selected_meeting_time(when2meet_client: TestClient, user_headers):
    """Verify direct room-booking helper rejects meetings without selected time."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "No Time Helper", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = PydanticObjectId(create_resp.json()["id"])
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, event_id)
    assert event is not None

    with pytest.raises(HTTPException) as exc_info:
        portal.call(routes._book_room, event, "3.2", None, "507f1f77bcf86cd799439011")

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Selected meeting time is not set"


def test_save_booked_room_requires_booking_lock(when2meet_client: TestClient, user_headers):
    """Verify booked room persistence requires the booking lock."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Lost Lock", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = PydanticObjectId(create_resp.json()["id"])
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, event_id)
    assert event is not None

    with pytest.raises(HTTPException) as exc_info:
        portal.call(routes._save_booked_room, event, routes.BookedRoom(room_id="3.2"))

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Room is already booked for this meeting"


def test_replace_booked_room_requires_booking_lock(when2meet_client: TestClient, user_headers):
    """Verify booked room replacement requires the booking lock."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Replace Lost Lock", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = PydanticObjectId(create_resp.json()["id"])
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, event_id)
    assert event is not None

    with pytest.raises(HTTPException) as exc_info:
        portal.call(routes._replace_booked_room, event, routes.BookedRoom(room_id="3.2"))

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Room booking is already being changed for this meeting"


def test_booked_room_management_requires_outlook_booking_id():
    """Verify unmanaged room bookings cannot be edited through Room Booking."""
    with pytest.raises(HTTPException) as exc_info:
        routes._manageable_booking_id(routes.BookedRoom(room_id="3.2"))

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Stored room booking cannot be managed"


def test_update_room_booking_requires_booked_room(when2meet_client: TestClient, user_headers):
    """Verify direct booking update helper requires a stored room booking."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "No Stored Booking", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = PydanticObjectId(create_resp.json()["id"])
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, event_id)
    assert event is not None

    with pytest.raises(HTTPException) as exc_info:
        portal.call(
            partial(
                routes._update_room_booking,
                event,
                selected_time=True,
                booking_title=None,
                actor_user_id="507f1f77bcf86cd799439011",
            )
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Room is not booked for this meeting"


def test_update_room_booking_requires_selected_time(when2meet_client: TestClient, user_headers):
    """Verify direct booking update helper requires selected meeting time."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "No Selected Time", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = PydanticObjectId(create_resp.json()["id"])
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, event_id)
    assert event is not None
    event.booked_room = routes.BookedRoom(room_id="3.2", outlook_booking_id="booking-1")

    with pytest.raises(HTTPException) as exc_info:
        portal.call(
            partial(
                routes._update_room_booking,
                event,
                selected_time=True,
                booking_title=None,
                actor_user_id="507f1f77bcf86cd799439011",
            )
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Selected meeting time is not set"


def test_book_room_rejects_unavailable_room(when2meet_client: TestClient, user_headers):
    """Verify room-booking can-book denial prevents booking persistence."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Unavailable Room", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": False, "reason_why_cannot": "No access"})
        )

        response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )

    assert response.status_code == 400
    assert response.json()["detail"] == "No access"

    get_response = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=user_headers)
    assert get_response.status_code == 200
    assert get_response.json()["booked_room"] is None

    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    assert event.room_booking_in_progress is False


def test_book_room_rejects_concurrent_booking_attempt(when2meet_client: TestClient, user_headers):
    """Verify an in-progress booking lock prevents a second upstream booking."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Concurrent Room", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    event.room_booking_in_progress = True
    portal.call(event.save)

    with respx.mock(assert_all_called=False) as respx_mock:
        can_book_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        booking_route = respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2"))
        )

        response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )

    assert response.status_code == 409
    assert response.json()["detail"] == "Room booking is already in progress for this meeting"
    assert can_book_route.called is False
    assert booking_route.called is False


def test_book_room_rejects_duplicate_meeting_booking(when2meet_client: TestClient, user_headers):
    """Verify a meeting cannot create multiple room bookings."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Duplicate Room", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2", outlook_booking_id="booking/1"))
        )

        first_response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )

    assert first_response.status_code == 200

    second_response = when2meet_client.post(
        f"/api/v0/meetings/{event_id}/book-room",
        json={"room_id": "3.3"},
        headers=user_headers,
    )
    assert second_response.status_code == 409
    assert second_response.json()["detail"] == "Room is already booked for this meeting"


def test_owner_changes_selected_time_updates_room_booking(when2meet_client: TestClient, user_headers):
    """Verify changing selected time updates the persisted room booking."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={
            "name": "Move Time",
            "slots": ["2027-06-15T10:00:00Z", "2027-06-15T12:00:00Z"],
            "timezone": "UTC",
        },
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )
    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2", outlook_booking_id="booking/1"))
        )
        book_response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )
    assert book_response.status_code == 200

    with respx.mock(assert_all_called=True) as respx_mock:
        patch_route = respx_mock.patch(_booking_url("booking/1")).mock(
            return_value=httpx.Response(200, json=_created_booking("3.2", outlook_booking_id="booking/1"))
        )
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}",
            json={"selected_time": {"start": "2027-06-15T12:00:00+03:00", "end": "2027-06-15T13:00:00+03:00"}},
            headers=user_headers,
        )

    assert response.status_code == 200
    assert response.json()["selected_time"] == {
        "start": "2027-06-15T12:00:00+03:00",
        "end": "2027-06-15T13:00:00+03:00",
    }
    assert patch_route.calls.last is not None
    patch_request = patch_route.calls.last.request
    assert patch_request.headers["Authorization"] == f"Bearer {room_booking_local_token()}"
    assert json.loads(patch_request.content) == {
        "title": None,
        "start": "2027-06-15T12:00:00+03:00",
        "end": "2027-06-15T13:00:00+03:00",
    }


def test_owner_renames_meeting_without_updating_room_booking(when2meet_client: TestClient, user_headers):
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Original meeting name")

    with respx.mock(assert_all_called=False):
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}",
            json={"name": "Renamed meeting"},
            headers=user_headers,
        )

    assert response.status_code == 200
    assert response.json()["name"] == "Renamed meeting"
    assert response.json()["booked_room"]["outlook_booking_id"] == "booking/1"


def test_owner_renames_and_reschedules_meeting_without_updating_booking_title(
    when2meet_client: TestClient,
    user_headers,
):
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Original meeting name")

    with respx.mock(assert_all_called=True) as respx_mock:
        patch_route = respx_mock.patch(_booking_url("booking/1")).mock(
            return_value=httpx.Response(200, json=_created_booking("3.2", outlook_booking_id="booking/1"))
        )
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}",
            json={
                "name": "Renamed meeting",
                "selected_time": {"start": "2027-06-15T12:00:00Z", "end": "2027-06-15T13:00:00Z"},
            },
            headers=user_headers,
        )

    assert response.status_code == 200
    assert response.json()["name"] == "Renamed meeting"
    assert patch_route.calls.last is not None
    assert json.loads(patch_route.calls.last.request.content) == {
        "title": None,
        "start": "2027-06-15T12:00:00Z",
        "end": "2027-06-15T13:00:00Z",
    }


@pytest.mark.parametrize(
    ("event_update", "expected_field", "expected_value"),
    [
        (
            {"selected_time": {"start": "2027-06-15T12:00:00Z", "end": "2027-06-15T13:00:00Z"}},
            "selected_time",
            {"start": "2027-06-15T12:00:00Z", "end": "2027-06-15T13:00:00Z"},
        ),
    ],
)
def test_owner_updates_meeting_when_room_booking_is_already_deleted(
    when2meet_client: TestClient,
    user_headers,
    event_update,
    expected_field,
    expected_value,
):
    """Verify a stale room reference does not prevent updating the meeting."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Update Missing Room")

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.patch(_booking_url("booking/1")).mock(
            return_value=httpx.Response(404, json={"detail": "Booking not found"})
        )
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}",
            json=event_update,
            headers=user_headers,
        )

    assert response.status_code == 200
    assert response.json()[expected_field] == expected_value
    assert response.json()["booked_room"] is None

    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    assert event.room_booking_in_progress is False


def test_owner_cannot_clear_selected_time_while_room_is_booked(when2meet_client: TestClient, user_headers):
    """Verify selected time cannot be cleared while an external room booking exists."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Clear Time", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )
    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2", outlook_booking_id="booking/1"))
        )
        book_response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )
    assert book_response.status_code == 200

    response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": None},
        headers=user_headers,
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Cannot clear selected meeting time while a room is booked"


@pytest.mark.parametrize(
    "event_update",
    [
        {"name": "Still Locked"},
        {"selected_time": {"start": "2027-06-15T12:00:00Z", "end": "2027-06-15T13:00:00Z"}},
    ],
)
def test_update_booked_room_lock_conflict_returns_conflict(when2meet_client: TestClient, user_headers, event_update):
    """Verify meeting updates that would touch room booking respect the booking lock."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Locked Update")
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    event.room_booking_in_progress = True
    portal.call(event.save)

    response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json=event_update,
        headers=user_headers,
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Room booking is already being changed for this meeting"


def test_update_booked_room_releases_lock_when_upstream_update_fails(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify failed upstream booking update does not leave the meeting locked."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Fail Update")

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.patch(_booking_url("booking/1")).mock(return_value=httpx.Response(503))
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}",
            json={"selected_time": {"start": "2027-06-15T12:00:00Z", "end": "2027-06-15T13:00:00Z"}},
            headers=user_headers,
        )

    assert response.status_code == 502
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    assert event.room_booking_in_progress is False


def test_update_booked_room_returns_bad_request_if_locked_booking_disappears(
    when2meet_client: TestClient,
    user_headers,
    monkeypatch,
):
    """Verify meeting update reloads room booking state after acquiring the lock."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Lost Room Update")
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    _patch_second_event_get(monkeypatch, event, _event_without_booked_room(event.model_copy(deep=True)))

    response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T12:00:00Z", "end": "2027-06-15T13:00:00Z"}},
        headers=user_headers,
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Room is not booked for this meeting"


def test_owner_changes_booked_room(when2meet_client: TestClient, user_headers):
    """Verify owner can replace the room booking tied to a meeting."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Change Room", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )
    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2", outlook_booking_id="booking/1"))
        )
        book_response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )
    assert book_response.status_code == 200

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.3/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        new_booking_route = respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.3", outlook_booking_id="booking/2"))
        )
        old_delete_route = respx_mock.delete(_booking_url("booking/1")).mock(
            return_value=httpx.Response(200, content=b"null")
        )
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.3", "title": "Replacement booking"},
            headers=user_headers,
        )

    assert response.status_code == 200
    assert response.json()["booked_room"] == {
        "room_id": "3.3",
        "outlook_booking_id": "booking/2",
        "outlook_entry_id": "entry-1",
    }
    assert new_booking_route.called
    assert new_booking_route.calls.last is not None
    assert json.loads(new_booking_route.calls.last.request.content)["title"] == "Replacement booking"
    assert old_delete_route.called


def test_owner_changes_booked_room_when_old_booking_is_already_deleted(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify a missing old external booking does not prevent replacing it."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Change Missing Room")

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.3/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.3", outlook_booking_id="booking/2"))
        )
        respx_mock.delete(_booking_url("booking/1")).mock(
            return_value=httpx.Response(404, json={"detail": "Booking not found"})
        )
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.3"},
            headers=user_headers,
        )

    assert response.status_code == 200
    assert response.json()["booked_room"]["room_id"] == "3.3"
    assert response.json()["booked_room"]["outlook_booking_id"] == "booking/2"


def test_change_booked_room_requires_existing_booking(when2meet_client: TestClient, user_headers):
    """Verify room change requires an existing meeting room booking."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "No Room To Change", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}/book-room",
        json={"room_id": "3.3"},
        headers=user_headers,
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Room is not booked for this meeting"


def test_change_booked_room_requires_selected_time(when2meet_client: TestClient, user_headers):
    """Verify stored booking cannot be changed if selected time disappeared."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Missing Time Change")
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    event.selected_time = None
    portal.call(event.save)

    response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}/book-room",
        json={"room_id": "3.3"},
        headers=user_headers,
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Selected meeting time is not set"


def test_change_booked_room_lock_conflict_returns_conflict(when2meet_client: TestClient, user_headers):
    """Verify room changes respect the booking lock."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Locked Change")
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    event.room_booking_in_progress = True
    portal.call(event.save)

    response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}/book-room",
        json={"room_id": "3.3"},
        headers=user_headers,
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Room booking is already being changed for this meeting"


def test_change_booked_room_returns_not_found_if_locked_meeting_disappears(
    when2meet_client: TestClient,
    user_headers,
    monkeypatch,
):
    """Verify room change handles a meeting removed after lock acquisition."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Lost Change")
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    _patch_second_event_get(monkeypatch, event, None)

    response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}/book-room",
        json={"room_id": "3.3"},
        headers=user_headers,
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Meeting not found"


def test_change_booked_room_returns_bad_request_if_locked_booking_disappears(
    when2meet_client: TestClient,
    user_headers,
    monkeypatch,
):
    """Verify room change handles a room booking cleared after lock acquisition."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Lost Room Change")
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    _patch_second_event_get(monkeypatch, event, _event_without_booked_room(event.model_copy(deep=True)))

    response = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}/book-room",
        json={"room_id": "3.3"},
        headers=user_headers,
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Room is not booked for this meeting"


def test_change_booked_room_rolls_back_new_booking_when_old_cancel_fails(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify failed room replacement cancels the newly created booking."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Rollback Change")

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.3/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.3", outlook_booking_id="booking/2"))
        )
        old_delete_route = respx_mock.delete(_booking_url("booking/1")).mock(return_value=httpx.Response(503))
        new_delete_route = respx_mock.delete(_booking_url("booking/2")).mock(
            return_value=httpx.Response(200, content=b"null")
        )
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.3"},
            headers=user_headers,
        )

    assert response.status_code == 502
    assert old_delete_route.called
    assert new_delete_route.called
    get_response = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=user_headers)
    assert get_response.status_code == 200
    assert get_response.json()["booked_room"]["room_id"] == "3.2"


def test_change_booked_room_logs_failed_rollback_when_new_cancel_fails(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify room change still returns upstream error if rollback cancellation also fails."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Rollback Failure")

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.3/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.3", outlook_booking_id="booking/2"))
        )
        old_delete_route = respx_mock.delete(_booking_url("booking/1")).mock(return_value=httpx.Response(503))
        new_delete_route = respx_mock.delete(_booking_url("booking/2")).mock(return_value=httpx.Response(503))
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.3"},
            headers=user_headers,
        )

    assert response.status_code == 502
    assert old_delete_route.called
    assert new_delete_route.called


def test_change_booked_room_same_room_is_noop(when2meet_client: TestClient, user_headers):
    """Verify changing to the already booked room does not call Room Booking."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Same Room", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )
    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2", outlook_booking_id="booking/1"))
        )
        book_response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )
    assert book_response.status_code == 200

    with respx.mock(assert_all_called=False) as respx_mock:
        can_book_route = respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )

    assert response.status_code == 200
    assert response.json()["booked_room"]["room_id"] == "3.2"
    assert can_book_route.called is False


def test_change_booked_room_same_room_updates_title(when2meet_client: TestClient, user_headers):
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Same Room Title")

    with respx.mock(assert_all_called=True) as respx_mock:
        patch_route = respx_mock.patch(_booking_url("booking/1")).mock(
            return_value=httpx.Response(200, json=_created_booking("3.2", outlook_booking_id="booking/1"))
        )
        response = when2meet_client.patch(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2", "title": "Updated booking title"},
            headers=user_headers,
        )

    assert response.status_code == 200
    assert patch_route.calls.last is not None
    assert json.loads(patch_route.calls.last.request.content) == {
        "title": "Updated booking title",
        "start": None,
        "end": None,
    }


def test_owner_cancels_booked_room(when2meet_client: TestClient, user_headers):
    """Verify owner can cancel the external room booking and clear meeting state."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Cancel Room", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )
    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2", outlook_booking_id="booking/1"))
        )
        book_response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )
    assert book_response.status_code == 200

    with respx.mock(assert_all_called=True) as respx_mock:
        delete_route = respx_mock.delete(_booking_url("booking/1")).mock(
            return_value=httpx.Response(200, content=b"null")
        )
        response = when2meet_client.delete(f"/api/v0/meetings/{event_id}/book-room", headers=user_headers)

    assert response.status_code == 200
    assert response.json()["booked_room"] is None
    assert delete_route.calls.last is not None
    assert delete_route.calls.last.request.headers["Authorization"] == f"Bearer {room_booking_local_token()}"


def test_owner_cancels_booked_room_when_booking_is_already_deleted(
    when2meet_client: TestClient,
    user_headers,
):
    """Verify a missing external booking is reconciled with the meeting state."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Cancel Missing Room")

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.delete(_booking_url("booking/1")).mock(
            return_value=httpx.Response(404, json={"detail": "Booking not found"})
        )
        response = when2meet_client.delete(f"/api/v0/meetings/{event_id}/book-room", headers=user_headers)

    assert response.status_code == 200
    assert response.json()["booked_room"] is None


def test_cancel_booked_room_requires_existing_booking(when2meet_client: TestClient, user_headers):
    """Verify room cancellation requires an existing meeting room booking."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "No Room To Cancel", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    response = when2meet_client.delete(f"/api/v0/meetings/{event_id}/book-room", headers=user_headers)

    assert response.status_code == 400
    assert response.json()["detail"] == "Room is not booked for this meeting"


def test_cancel_booked_room_lock_conflict_returns_conflict(when2meet_client: TestClient, user_headers):
    """Verify room cancellation respects the booking lock."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Locked Cancel")
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    event.room_booking_in_progress = True
    portal.call(event.save)

    response = when2meet_client.delete(f"/api/v0/meetings/{event_id}/book-room", headers=user_headers)

    assert response.status_code == 409
    assert response.json()["detail"] == "Room booking is already being changed for this meeting"


def test_cancel_booked_room_returns_not_found_if_locked_meeting_disappears(
    when2meet_client: TestClient,
    user_headers,
    monkeypatch,
):
    """Verify room cancellation handles a meeting removed after lock acquisition."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Lost Cancel")
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    _patch_second_event_get(monkeypatch, event, None)

    response = when2meet_client.delete(f"/api/v0/meetings/{event_id}/book-room", headers=user_headers)

    assert response.status_code == 404
    assert response.json()["detail"] == "Meeting not found"


def test_cancel_booked_room_returns_bad_request_if_locked_booking_disappears(
    when2meet_client: TestClient,
    user_headers,
    monkeypatch,
):
    """Verify room cancellation handles a booking cleared after lock acquisition."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Lost Room Cancel")
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    _patch_second_event_get(monkeypatch, event, _event_without_booked_room(event.model_copy(deep=True)))

    response = when2meet_client.delete(f"/api/v0/meetings/{event_id}/book-room", headers=user_headers)

    assert response.status_code == 400
    assert response.json()["detail"] == "Room is not booked for this meeting"


def test_cancel_booked_room_releases_lock_when_upstream_cancel_fails(when2meet_client: TestClient, user_headers):
    """Verify failed upstream room cancellation releases the meeting lock."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Fail Cancel")

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.delete(_booking_url("booking/1")).mock(return_value=httpx.Response(503))
        response = when2meet_client.delete(f"/api/v0/meetings/{event_id}/book-room", headers=user_headers)

    assert response.status_code == 502
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    assert event.room_booking_in_progress is False


def test_delete_meeting_cancels_booked_room(when2meet_client: TestClient, user_headers):
    """Verify deleting a meeting cancels its external room booking first."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Delete With Room", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"selected_time": {"start": "2027-06-15T10:00:00Z", "end": "2027-06-15T11:00:00Z"}},
        headers=user_headers,
    )
    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.get(f"{ROOM_BOOKING_API_URL}/s2s/room/3.2/can-book").mock(
            return_value=httpx.Response(200, json={"can_book": True, "reason_why_cannot": ""})
        )
        respx_mock.post(f"{ROOM_BOOKING_API_URL}/s2s/bookings/").mock(
            return_value=httpx.Response(200, json=_created_booking("3.2", outlook_booking_id="booking/1"))
        )
        book_response = when2meet_client.post(
            f"/api/v0/meetings/{event_id}/book-room",
            json={"room_id": "3.2"},
            headers=user_headers,
        )
    assert book_response.status_code == 200

    with respx.mock(assert_all_called=True) as respx_mock:
        delete_route = respx_mock.delete(_booking_url("booking/1")).mock(
            return_value=httpx.Response(200, content=b"null")
        )
        response = when2meet_client.delete(f"/api/v0/meetings/{event_id}", headers=user_headers)

    assert response.status_code == 204
    assert delete_route.called
    get_response = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=user_headers)
    assert get_response.status_code == 404


def test_delete_meeting_when_room_booking_is_already_deleted(when2meet_client: TestClient, user_headers):
    """Verify a missing external booking does not prevent deleting the meeting."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Delete Missing Room")

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.delete(_booking_url("booking/1")).mock(
            return_value=httpx.Response(404, json={"detail": "Booking not found"})
        )
        response = when2meet_client.delete(f"/api/v0/meetings/{event_id}", headers=user_headers)

    assert response.status_code == 204
    get_response = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=user_headers)
    assert get_response.status_code == 404


def test_delete_meeting_lock_conflict_returns_conflict(when2meet_client: TestClient, user_headers):
    """Verify meeting deletion respects the room booking lock."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Locked Delete")
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    event.room_booking_in_progress = True
    portal.call(event.save)

    response = when2meet_client.delete(f"/api/v0/meetings/{event_id}", headers=user_headers)

    assert response.status_code == 409
    assert response.json()["detail"] == "Room booking is already being changed for this meeting"


def test_delete_meeting_releases_lock_when_room_cancel_fails(when2meet_client: TestClient, user_headers):
    """Verify failed upstream cancellation does not leave the meeting locked."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Fail Delete")

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.delete(_booking_url("booking/1")).mock(return_value=httpx.Response(503))
        response = when2meet_client.delete(f"/api/v0/meetings/{event_id}", headers=user_headers)

    assert response.status_code == 502
    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    assert event.room_booking_in_progress is False


def test_delete_meeting_clears_booked_room_when_db_delete_fails(
    when2meet_client: TestClient,
    user_headers,
    monkeypatch,
):
    """Verify local booking reference is cleared if DB delete fails after upstream cancellation."""
    event_id = _book_meeting_room(when2meet_client, user_headers, name="Fail DB Delete")

    async def fail_delete_event(_event):
        raise RuntimeError("db delete failed")

    monkeypatch.setattr(events_repo, "delete_event", fail_delete_event)

    with respx.mock(assert_all_called=True) as respx_mock:
        respx_mock.delete(_booking_url("booking/1")).mock(return_value=httpx.Response(200, content=b"null"))
        with pytest.raises(RuntimeError, match="db delete failed"):
            when2meet_client.delete(f"/api/v0/meetings/{event_id}", headers=user_headers)

    portal = when2meet_client.portal
    assert portal is not None
    event = portal.call(events_repo.read, PydanticObjectId(event_id))
    assert event is not None
    assert event.booked_room is None
    assert event.room_booking_in_progress is False


def test_patch_event_not_found(when2meet_client: TestClient, user_headers):
    """Verify updating an unknown event keeps the API contract stable."""
    patch_resp = when2meet_client.patch(
        "/api/v0/meetings/missing-event",
        json={"name": "Updated Name"},
        headers=user_headers,
    )

    assert patch_resp.status_code == 404
    assert patch_resp.json()["detail"] == "Meeting not found"


@pytest.mark.parametrize("slots", [None, []], ids=["null", "empty"])
def test_patch_event_rejects_missing_intervals_without_changing_meeting(
    when2meet_client: TestClient, user_headers, slots
):
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Slot Meeting", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    assert create_resp.status_code == 201
    meeting = create_resp.json()
    url = f"/api/v0/meetings/{meeting['id']}"

    response = when2meet_client.patch(url, json={"name": "Invalid rename", "slots": slots}, headers=user_headers)

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "slots"]
    assert "Meeting must have at least one slot" in response.json()["detail"][0]["msg"]
    assert when2meet_client.get(url, headers=user_headers).json() == meeting


def test_patch_event_without_slots_preserves_intervals(when2meet_client: TestClient, user_headers):
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Slot Meeting", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    assert create_resp.status_code == 201
    meeting = create_resp.json()

    response = when2meet_client.patch(
        f"/api/v0/meetings/{meeting['id']}", json={"name": "Renamed"}, headers=user_headers
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Renamed"
    assert response.json()["slots"] == meeting["slots"]
    assert response.json()["archive_after"] == meeting["archive_after"]


def test_patch_event_preserves_hidden_participant_slots(when2meet_client: TestClient, user_headers):
    """Verify removed event slots stay in participant availability."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Slot Meeting", "slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )

    patch_resp = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}", json={"slots": ["2027-06-15T10:00:00Z"]}, headers=user_headers
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["participants"][0]["availability"] == ["2027-06-15T11:00:00Z"]

    patch_resp = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["participants"][0]["availability"] == ["2027-06-15T11:00:00Z"]


def test_update_participant_keeps_hidden_slots(when2meet_client: TestClient, user_headers):
    """Verify editing availability does not discard slots hidden by the organizer."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={
            "name": "Hidden Slot Meeting",
            "slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z", "2027-06-15T12:00:00Z"],
        },
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )

    patch_resp = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"slots": ["2027-06-15T10:00:00Z", "2027-06-15T12:00:00Z"]},
        headers=user_headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["participants"][0]["availability"] == ["2027-06-15T11:00:00Z"]

    update_resp = when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T12:00:00Z"]},
        headers=user_headers,
    )
    assert update_resp.status_code == 200
    assert update_resp.json()["participants"][0]["availability"] == [
        "2027-06-15T11:00:00Z",
        "2027-06-15T12:00:00Z",
    ]

    patch_resp = when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={
            "slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z", "2027-06-15T12:00:00Z"],
        },
        headers=user_headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["participants"][0]["availability"] == [
        "2027-06-15T11:00:00Z",
        "2027-06-15T12:00:00Z",
    ]


def test_update_participant_deduplicates_hidden_slots_from_full_payload(when2meet_client: TestClient, user_headers):
    """Verify full frontend payloads do not duplicate previously hidden slots."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={
            "name": "Full Payload Meeting",
            "slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z", "2027-06-15T12:00:00Z"],
        },
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )
    when2meet_client.patch(
        f"/api/v0/meetings/{event_id}",
        json={"slots": ["2027-06-15T10:00:00Z", "2027-06-15T12:00:00Z"]},
        headers=user_headers,
    )

    update_resp = when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T11:00:00Z", "2027-06-15T12:00:00Z"]},
        headers=user_headers,
    )

    assert update_resp.status_code == 200
    assert update_resp.json()["participants"][0]["availability"] == [
        "2027-06-15T11:00:00Z",
        "2027-06-15T12:00:00Z",
    ]


def test_delete_event(when2meet_client: TestClient, user_headers, auth_header_factory):
    """Verify event deletion restricted to owner."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings", json={"name": "Delete Me", "slots": ["2027-06-15T10:00:00Z"]}, headers=user_headers
    )
    event_id = create_resp.json()["id"]

    other_headers = auth_header_factory("507f1f77bcf86cd799439057", "other@example.com")
    del_resp = when2meet_client.delete(f"/api/v0/meetings/{event_id}", headers=other_headers)
    assert del_resp.status_code == 403

    del_resp = when2meet_client.delete(f"/api/v0/meetings/{event_id}", headers=user_headers)
    assert del_resp.status_code == 204

    get_resp = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=user_headers)
    assert get_resp.status_code == 404


def test_update_participant_upserts_by_authenticated_user(when2meet_client: TestClient, user_headers):
    """Verify participant availability is tied to the authenticated user."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Participant Meeting", "slots": ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    part_data = {"availability": ["2027-06-15T10:00:00Z"]}
    resp = when2meet_client.put(f"/api/v0/meetings/{event_id}/participants", json=part_data, headers=user_headers)
    assert resp.status_code == 200
    data = resp.json()
    part = data["participants"][0]
    assert part["user_id"] == "507f1f77bcf86cd799439011"
    assert part["email"] == "guard-author@innopolis.university"
    assert part["name"] == "Guard Author"
    assert part["telegram"] is None
    assert part["availability"] == ["2027-06-15T10:00:00Z"]

    get_resp = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=user_headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["participants"][0]["email"] == "guard-author@innopolis.university"

    resp = when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T11:00:00Z"]},
        headers=user_headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["participants"]) == 1
    assert data["participants"][0]["availability"] == ["2027-06-15T11:00:00Z"]


def test_participant_profile_fallback_when_accounts_user_missing(
    when2meet_client: TestClient,
    user_headers,
    auth_header_factory,
):
    """Verify missing Accounts profile keeps participant availability visible."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Missing Profile", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]
    other_headers = auth_header_factory("507f1f77bcf86cd799439057", "other@example.com")

    response = when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T10:00:00Z"]},
        headers=other_headers,
    )
    assert response.status_code == 200
    participant = response.json()["participants"][0]
    assert participant["user_id"] == "507f1f77bcf86cd799439057"
    assert participant["email"] is None
    assert participant["name"] is None
    assert participant["telegram"] is None
    assert participant["availability"] == ["2027-06-15T10:00:00Z"]


def test_participant_profile_fallback_when_accounts_enrichment_fails(
    when2meet_client: TestClient,
    user_headers,
    monkeypatch,
):
    """Verify Accounts failures do not hide participant availability."""

    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Accounts Failure", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )

    async def fail_get_users(user_ids: list[str]):
        raise ValueError("Accounts unavailable")

    monkeypatch.setattr(when2meet_client.app.state.inh_accounts, "get_users", fail_get_users)

    response = when2meet_client.get(f"/api/v0/meetings/{event_id}", headers=user_headers)

    assert response.status_code == 200
    participant = response.json()["participants"][0]
    assert participant["user_id"] == "507f1f77bcf86cd799439011"
    assert participant["email"] is None
    assert participant["name"] is None
    assert participant["telegram"] is None
    assert participant["availability"] == ["2027-06-15T10:00:00Z"]


def test_update_participant_rejects_extra_fields(when2meet_client: TestClient, user_headers):
    """Verify participant body does not accept user_id, name, or if_needed."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Participant Body", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    resp = when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={
            "user_id": "507f1f77bcf86cd799439057",
            "name": "Legacy Name",
            "availability": ["2027-06-15T10:00:00Z"],
            "if_needed": ["2027-06-15T10:00:00Z"],
        },
        headers=user_headers,
    )
    assert resp.status_code == 422


def test_update_participant_accepts_slots_outside_current_event_grid(when2meet_client: TestClient, user_headers):
    """Verify participants can save slots outside the current event grid."""
    event_data = {"name": "Slot Bound", "slots": ["2027-06-15T10:00:00Z"]}
    create_response = when2meet_client.post("/api/v0/meetings", json=event_data, headers=user_headers)
    event_id = create_response.json()["id"]

    participant_data = {"availability": ["2027-06-15T12:00:00Z"]}
    response = when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants", json=participant_data, headers=user_headers
    )
    assert response.status_code == 200
    assert response.json()["participants"][0]["availability"] == ["2027-06-15T12:00:00Z"]


def test_update_participant_event_not_found(when2meet_client: TestClient, user_headers):
    """Verify participant updates fail clearly for unknown event references."""
    response = when2meet_client.put(
        "/api/v0/meetings/missing-event/participants",
        json={"availability": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Meeting not found"


def test_delete_participant(when2meet_client: TestClient, user_headers, auth_header_factory):
    """Verify participant deletion by owner or participant themselves."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings", json={"name": "Participant Admin", "slots": ["2027-06-15T10:00:00Z"]}, headers=user_headers
    )
    event_id = create_resp.json()["id"]

    other_headers = auth_header_factory("507f1f77bcf86cd799439057", "other@example.com")
    when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T10:00:00Z"]},
        headers=other_headers,
    )

    del_resp = when2meet_client.delete(
        f"/api/v0/meetings/{event_id}/participants/507f1f77bcf86cd799439057", headers=user_headers
    )
    assert del_resp.status_code == 200
    assert len(del_resp.json()["participants"]) == 0

    when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T10:00:00Z"]},
        headers=other_headers,
    )

    del_resp = when2meet_client.delete(
        f"/api/v0/meetings/{event_id}/participants/507f1f77bcf86cd799439057", headers=other_headers
    )
    assert del_resp.status_code == 200
    assert len(del_resp.json()["participants"]) == 0

    when2meet_client.put(
        f"/api/v0/meetings/{event_id}/participants",
        json={"availability": ["2027-06-15T10:00:00Z"]},
        headers=other_headers,
    )
    random_headers = auth_header_factory("random-user", "random@example.com")
    del_resp = when2meet_client.delete(
        f"/api/v0/meetings/{event_id}/participants/507f1f77bcf86cd799439057", headers=random_headers
    )
    assert del_resp.status_code == 403


def test_delete_participant_not_found(when2meet_client: TestClient, user_headers):
    """Verify participant deletion distinguishes missing participant from missing event."""
    create_resp = when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Participant Missing", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    event_id = create_resp.json()["id"]

    del_resp = when2meet_client.delete(f"/api/v0/meetings/{event_id}/participants/missing-user", headers=user_headers)

    assert del_resp.status_code == 404
    assert del_resp.json()["detail"] == "Participant not found"


def test_events_query_param_does_not_search(when2meet_client: TestClient, user_headers):
    """Verify GET /meetings/ ignores search params and returns owned events."""
    when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Unique Searchable Name", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )
    when2meet_client.post(
        "/api/v0/meetings",
        json={"name": "Common Name", "description": "Searchable Description", "slots": ["2027-06-15T10:00:00Z"]},
        headers=user_headers,
    )

    resp = when2meet_client.get("/api/v0/meetings/?q=Unique", headers=user_headers)
    assert resp.status_code == 200
    assert {event["name"] for event in resp.json()} == {"Unique Searchable Name", "Common Name"}


def test_slot_normalization_and_sorting(when2meet_client: TestClient, user_headers):
    """Verify backend ensures consistent slot format and order."""
    event_data = {
        "name": "Normalization",
        "slots": ["2027-06-15T11:00:00.123Z", "2027-06-15T10:00:00Z"],
    }
    response = when2meet_client.post("/api/v0/meetings", json=event_data, headers=user_headers)
    assert response.status_code == 201
    data = response.json()
    assert data["slots"] == ["2027-06-15T10:00:00Z", "2027-06-15T11:00:00Z"]
