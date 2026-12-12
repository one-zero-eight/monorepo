import datetime as dtm
import io
import zipfile

import pytest
from fastapi.testclient import TestClient
from icalendar import Calendar

from src.common_datetime import MOSCOW_TZ, moscow_today
from tests.music_room.conftest import REGISTERED_TELEGRAM_ID


def booking_body(day_offset: int = 1, hour: int = 10, duration: float = 1) -> dict:
    start = dtm.datetime.combine(moscow_today() + dtm.timedelta(days=day_offset), dtm.time(hour))
    return {"time_start": start.isoformat(), "time_end": (start + dtm.timedelta(hours=duration)).isoformat()}


def test_registration_conflicts_and_unknown_accounts(
    music_room_client: TestClient, registered_user: dict, bot_user_headers
):
    duplicate = music_room_client.post(
        "/auth/registration",
        params={"telegram_id": REGISTERED_TELEGRAM_ID},
        headers=bot_user_headers(REGISTERED_TELEGRAM_ID),
    )
    assert duplicate.status_code == 409
    unknown = music_room_client.post("/auth/registration", params={"telegram_id": 4242}, headers=bot_user_headers(4242))
    assert unknown.status_code == 403


def test_booking_schedule_calendars_and_cancellation(
    music_room_client: TestClient, registered_user: dict, s2s_headers: dict, bot_user_headers
):
    headers = bot_user_headers(REGISTERED_TELEGRAM_ID)
    profile = music_room_client.post(
        "/users/me/fill_profile", headers=headers, json={"name": "Test Musician", "alias": "test_musician"}
    )
    assert profile.status_code == 200
    body = booking_body()
    response = music_room_client.post("/bookings/", headers=headers, json=body)
    assert response.status_code == 200, response.text
    booking_id = response.json()["id"]
    mine = music_room_client.get("/bookings/my_bookings", headers=headers).json()
    assert [booking["id"] for booking in mine] == [booking_id]
    day = body["time_start"][:10]
    daily = music_room_client.get("/bookings/daily_bookings", params={"date": day})
    assert [booking["id"] for booking in daily.json()] == [booking_id]
    assert music_room_client.get("/users/me/remaining_daily_hours", headers=headers, params={"date": day}).json() == 1
    assert music_room_client.get("/users/me/remaining_weekly_hours", headers=headers, params={"date": day}).json() == 3
    schedule = music_room_client.get("/bookings/form_schedule")
    assert schedule.status_code == 200
    assert schedule.content.startswith(bytes.fromhex("89504e470d0a1a0a"))
    for path in ("/s2s/music-room.ics", f"/s2s/users/{registered_user['id']}/bookings.ics"):
        calendar = music_room_client.get(path, headers=s2s_headers)
        assert calendar.status_code == 200
        assert len(Calendar.from_ical(calendar.content).walk("VEVENT")) == 1
    export = music_room_client.get("/s2s/users/export", headers=s2s_headers)
    assert export.status_code == 200
    with zipfile.ZipFile(io.BytesIO(export.content)) as document:
        assert b"Test Musician" in document.read("word/document.xml")
    deleted = music_room_client.delete(f"/bookings/{booking_id}", headers=headers)
    assert deleted.json() is True
    assert music_room_client.get("/bookings/my_bookings", headers=headers).json() == []
    missing = music_room_client.delete(f"/bookings/{booking_id}", headers=headers)
    assert missing.status_code == 404


def test_booking_collisions_and_daily_limit(music_room_client: TestClient, registered_user: dict, bot_user_headers):
    headers = bot_user_headers(REGISTERED_TELEGRAM_ID)
    first = music_room_client.post("/bookings/", headers=headers, json=booking_body())
    assert first.status_code == 200
    collision = music_room_client.post("/bookings/", headers=headers, json=booking_body())
    assert collision.status_code == 409
    assert collision.json()["detail"] == "Overlapping bookings"
    daily = music_room_client.post("/bookings/", headers=headers, json=booking_body(hour=12, duration=2))
    assert daily.status_code == 409
    assert daily.json()["detail"] == "Not enough daily hours to book"


@pytest.mark.parametrize(
    ("booked_weekdays", "remaining_hours", "expected_status"),
    [
        pytest.param((0, 1), 0, 409, id="earlier-days-count"),
        pytest.param((5, 6), 0, 409, id="sunday-counts"),
        pytest.param((5, 7), 2, 200, id="next-monday-excluded"),
    ],
)
def test_booking_uses_calendar_week_allowance(
    music_room_client: TestClient,
    registered_user: dict,
    bot_user_headers,
    booked_weekdays: tuple[int, int],
    remaining_hours: int,
    expected_status: int,
):
    from src.music_room.models import Booking

    today = moscow_today()
    target = today + dtm.timedelta(days=(2 - today.weekday()) % 7 or 7)  # Upcoming Wednesday
    start_of_week = target - dtm.timedelta(days=target.weekday())

    async def seed_existing_bookings() -> None:
        async with music_room_client.app.state.sql_storage.sessionmaker.begin() as session:
            for weekday in booked_weekdays:
                start = dtm.datetime.combine(start_of_week + dtm.timedelta(days=weekday), dtm.time(10))
                session.add(
                    Booking(user_id=registered_user["id"], time_start=start, time_end=start + dtm.timedelta(hours=2))
                )

    assert music_room_client.portal is not None
    music_room_client.portal.call(seed_existing_bookings)
    headers = bot_user_headers(REGISTERED_TELEGRAM_ID)
    allowance = music_room_client.get(
        "/users/me/remaining_weekly_hours", headers=headers, params={"date": target.isoformat()}
    )
    assert allowance.status_code == 200
    assert allowance.json() == pytest.approx(remaining_hours)

    response = music_room_client.post(
        "/bookings/", headers=headers, json=booking_body(day_offset=(target - today).days)
    )
    assert response.status_code == expected_status
    if expected_status == 409:
        assert response.json()["detail"] == "Not enough weekly hours to book"
        bookings = music_room_client.get("/bookings/my_bookings", headers=headers).json()
        assert len(bookings) == 2


@pytest.mark.parametrize(
    ("minutes_from_now", "expected"),
    [(-30, False), (30, True), (7 * 24 * 60, True), (8 * 24 * 60, False)],
)
def test_booking_window_interprets_naive_api_times_in_moscow(
    minutes_from_now: int, expected: bool, monkeypatch: pytest.MonkeyPatch
):
    from src.music_room import tools

    now = dtm.datetime(2030, 1, 6, 22, tzinfo=dtm.UTC).astimezone(MOSCOW_TZ)
    monkeypatch.setattr(tools, "moscow_now", lambda: now)
    booking_time = (now + dtm.timedelta(minutes=minutes_from_now)).replace(tzinfo=None)
    assert tools.is_offset_correct(booking_time) is expected


def test_booking_rejects_closed_hours_and_distant_dates(
    music_room_client: TestClient, registered_user: dict, bot_user_headers
):
    headers = bot_user_headers(REGISTERED_TELEGRAM_ID)
    closed_hours = music_room_client.post("/bookings/", headers=headers, json=booking_body(hour=6))
    assert closed_hours.status_code == 403
    distant_date = music_room_client.post("/bookings/", headers=headers, json=booking_body(day_offset=9))
    assert distant_date.status_code == 400
