import datetime as dtm
from zlib import crc32

import httpx
import icalendar
import pytest
import respx
from fastapi import HTTPException
from fastapi.testclient import TestClient


@pytest.mark.parametrize("status", [401, 403, 503])
def test_assistant_errors_are_bad_gateway(schedule_client: TestClient, schedule_assistant, status: int):
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://assistant.test/s2s/event-groups").respond(status, text="unavailable")
        response = schedule_client.get("/event-groups/")
    assert response.status_code == 502
    assert response.json()["detail"] == f"Schedule Assistant request failed with status {status}"


def test_assistant_transport_failure_is_bad_gateway(schedule_client: TestClient, schedule_assistant):
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://assistant.test/s2s/event-groups").mock(side_effect=httpx.ConnectTimeout("timeout"))
        response = schedule_client.get("/event-groups/")
    assert response.status_code == 502
    assert response.json()["detail"] == "Schedule Assistant request failed"


@pytest.mark.parametrize("subscription", [False, True])
def test_room_booking_calendar_uses_current_contract(
    schedule_client: TestClient, auth_header_factory, subscription: bool
):

    user_headers = auth_header_factory("507f1f77bcf86cd799439011", "guard-author@innopolis.university")
    if subscription:
        profile = schedule_client.get("/users/me", headers=user_headers).json()
        path = f"/users/{profile['id']}/room-bookings.ics"
        key = schedule_client.post(
            "/users/me/get-schedule-access-key", params={"resource_path": path}, headers=user_headers
        ).json()["access_key"]["access_key"]
    booking = {
        "id": "booking-record",
        "room_id": "303",
        "title": "Комната",
        "start": "2026-10-15T10:00:00",
        "end": "2026-10-15T11:00:00Z",
        "outlook_booking_id": "outlook-id",
        "outlook_entry_id": "entry-id",
        "attendees": [],
    }
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://booking.test/prefix/v0/s2s/user/507f1f77bcf86cd799439011/bookings").respond(
            200, json=[booking]
        )
        response = (
            schedule_client.get(path, params={"access_key": key})
            if subscription
            else schedule_client.get("/users/me/room-bookings.ics", headers=user_headers)
        )
    assert response.status_code == 200
    request = route.calls[0].request
    assert request.headers["authorization"] == "Bearer local-test-token"
    assert request.headers["authorization"] != user_headers["Authorization"]
    assert "X-Innohassle-User-Id" not in request.headers
    start = dtm.datetime.fromisoformat(request.url.params["start"])
    end = dtm.datetime.fromisoformat(request.url.params["end"])
    assert start.timetz() == dtm.time(0, tzinfo=dtm.UTC)
    assert dtm.timedelta(days=14) <= end - start < dtm.timedelta(days=15)
    event = icalendar.Calendar.from_ical(response.content).walk("VEVENT")[0]
    assert str(event["uid"]) == f"room-booking-{crc32(b'outlook-id'):x}@innohassle.ru"
    assert str(event["summary"]) == "Комната"
    assert str(event["location"]) == "303"
    assert str(event["x-room-booking-id"]) == "outlook-id"
    assert event.decoded("dtstart") == dtm.datetime(2026, 10, 15, 10, tzinfo=dtm.UTC)


@pytest.mark.parametrize(
    "client, name, calendar",
    [
        ("room_booking", "Room Booking", "room-bookings"),
        ("music_room", "Music Room", "music-room"),
        ("events", "Events", "events"),
    ],
)
def test_disabled_personal_calendar_returns_503(schedule_client, user_headers, monkeypatch, client, name, calendar):
    monkeypatch.setattr(schedule_client.app.state, client, None)
    response = schedule_client.get(f"/users/me/{calendar}.ics", headers=user_headers)
    assert response.status_code == 503
    assert response.json()["detail"] == f"{name} integration is disabled"


def test_events_rejects_unpublished_export(schedule_client: TestClient):
    response = schedule_client.get("/events.ics", params={"only_published": False})
    assert response.status_code == 400
    assert response.json()["detail"] == "Events only supports published calendar exports"


def test_room_booking_requires_linked_account(schedule_client: TestClient):
    from src.schedule.modules.ics.utils import get_personal_room_bookings
    from src.schedule.modules.users.schemas import ViewUser

    user = ViewUser(
        id=1,
        email="unlinked@example.test",
        music_room_hidden=False,
        sports_hidden=False,
        moodle_hidden=False,
        events_hidden=False,
        room_bookings_hidden=False,
        ai_calendar_hidden=False,
    )
    assert schedule_client.portal is not None
    with pytest.raises(HTTPException) as error:
        schedule_client.portal.call(get_personal_room_bookings, user, schedule_client.app.state.room_booking)
    assert error.value.status_code == 404
    assert error.value.detail == "User has no innohassle account linked"


def test_events_and_assistant_use_separate_endpoints(schedule_client: TestClient, schedule_assistant):

    calendar = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
    with respx.mock(assert_all_called=True) as mock:
        assistant = mock.get("https://assistant.test/s2s/event-groups/group/schedule.ics").respond(200, text=calendar)
        events = mock.get("https://events.test/events.ics").respond(200, text=calendar)
        for index in range(2):
            assert schedule_client.get("/events.ics").content == calendar.encode()
            assert (
                schedule_client.get("/group.ics", params={"user_id": 1, "export_type": "default"}).content
                == calendar.encode()
            )
            assert events.calls[index].request.headers["authorization"] == "Bearer local-test-token"
            assert assistant.calls[index].request.headers["authorization"] == "Bearer local-test-token"


def test_disabled_assistant_leaves_local_groups_available(schedule_client):
    assert schedule_client.get("/event-groups/").status_code == 200
    response = schedule_client.get("/external.ics", params={"user_id": 1, "export_type": "group"})
    assert response.status_code == 503
    assert response.json()["detail"] == "Schedule Assistant integration is disabled"
