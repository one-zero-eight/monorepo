"""Signed receiver policies over real Music Room roles, bookings and exports."""

import importlib
import io
import zipfile

import httpx
import pytest
from httpxgen.io import write_client
from icalendar import Calendar

from scripts.generate_clients import client_schema
from scripts.service_openapi import select_service_operations
from src.auth.scopes import ACCOUNTS_ID_HEADER
from src.common_datetime import moscow_today
from src.music_room.models import User
from src.music_room.modules.users.schemas import UserStatus
from tests.auth_contract import service_scopes
from tests.music_room.conftest import ACTOR, OTHER, REGISTERED_TELEGRAM_ID
from tests.music_room.test_bookings import booking_body

AI_OPERATIONS = {
    ("get", "/users/me"),
    ("get", "/users/me/remaining_daily_hours"),
    ("get", "/users/me/remaining_weekly_hours"),
    ("get", "/bookings/my_bookings"),
    ("get", "/bookings/daily_bookings"),
    ("post", "/bookings/"),
    ("delete", "/bookings/{booking_id}"),
}
BOT_ONLY = {
    ("post", "/auth/registration"),
    ("get", "/auth/is_user_exists"),
    ("post", "/users/me/fill_profile"),
    ("get", "/users/user_id"),
    ("get", "/users/get_user"),
    ("post", "/users/sync_telegram_alias"),
    ("post", "/users/is_using_music_room"),
    ("get", "/bookings/form_schedule"),
    ("get", "/users/"),
    ("get", "/users/export"),
    ("post", "/users/set_status"),
}
S2S_PATHS = {
    "/s2s/music-room.ics",
    "/s2s/users/user_id",
    "/s2s/users/{local_user_id}/bookings.ics",
    "/s2s/users/export",
}


def credentials(make_service_token, scope="music-room/ai-tools", actor=ACTOR):
    return {"Authorization": f"Bearer {make_service_token(scope, actor=actor)}"}


def set_role(client, user_id, status):
    async def update():
        async with client.app.state.sql_storage.sessionmaker.begin() as session:
            user = await session.get(User, user_id)
            assert user is not None
            user.status = status

    client.portal.call(update)


def register_other(client, bot_user_headers):
    response = client.post("/auth/registration", headers=bot_user_headers(2002), params={"telegram_id": 2002})
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("method,path", sorted(AI_OPERATIONS | BOT_ONLY))
@pytest.mark.parametrize("scope", ["users", "music-room/s2s", "printers/bot", "music-room"])
def test_ordinary_operations_reject_legacy_wrong_service_s2s_and_bare_grants(
    music_room_client, make_service_token, method, path, scope
):
    response = music_room_client.request(
        method, path.replace("{booking_id}", "999"), headers=credentials(make_service_token, scope), json={}
    )
    assert response.status_code == (403 if scope.startswith("music-room/") and ":" not in scope else 401)


@pytest.mark.parametrize(
    "scope,actor,status",
    [
        ("music-room/ai-tools", None, 403),
        ("music-room/bot", ACTOR, 200),
        ("music-room/ai-tools:me", None, 401),
    ],
)
def test_exact_signed_actor_resolution(music_room_client, registered_user, make_service_token, scope, actor, status):
    assert (
        music_room_client.get("/users/me", headers=credentials(make_service_token, scope, actor)).status_code == status
    )


def test_credential_expiry_headers_and_telegram_profile_separation(
    music_room_client, registered_user, make_service_token, make_user_token
):
    expired = {
        "Authorization": f"Bearer {make_service_token('music-room/ai-tools', expires_in_seconds=-1)}",
        ACCOUNTS_ID_HEADER: ACTOR,
    }
    assert music_room_client.get("/users/me", headers=expired).status_code == 401
    user = {
        "Authorization": f"Bearer {make_user_token(ACTOR, 'guard-author@innopolis.university')}",
        ACCOUNTS_ID_HEADER: OTHER,
    }
    assert music_room_client.get("/users/me", headers=user).status_code == 200
    ai_telegram = {
        "Authorization": f"Bearer {make_service_token('music-room/ai-tools')}",
        "X-Telegram-User-Id": str(REGISTERED_TELEGRAM_ID),
    }
    assert music_room_client.get("/users/me", headers=ai_telegram).status_code == 403
    mixed = {**credentials(make_service_token), "X-Telegram-User-Id": str(REGISTERED_TELEGRAM_ID)}
    assert music_room_client.get("/users/me", headers=mixed).status_code == 200
    assert (
        music_room_client.get("/users/me", headers=credentials(make_service_token, actor="noncanonical")).status_code
        == 401
    )
    assert (
        music_room_client.get(
            "/users/me", headers=credentials(make_service_token, actor="507f1f77bcf86cd799439099")
        ).status_code
        == 403
    )


@pytest.mark.parametrize("method,path", sorted(BOT_ONLY))
@pytest.mark.parametrize("role", [UserStatus.LORD, UserStatus.ADMIN])
def test_ai_admin_role_never_grants_registration_profile_write_png_or_administration(
    music_room_client, registered_user, make_service_token, method, path, role
):
    set_role(music_room_client, registered_user["id"], role)
    response = music_room_client.request(
        method, path, headers=credentials(make_service_token), params={"as_bot": True}, json={}
    )
    assert response.status_code == 403


@pytest.mark.parametrize("role", [UserStatus.FREE, UserStatus.LORD, UserStatus.ADMIN])
def test_admin_requests_check_actual_requester_and_no_as_bot_bypass(
    music_room_client, registered_user, bot_user_headers, role
):
    set_role(music_room_client, registered_user["id"], role)
    auth = bot_user_headers(REGISTERED_TELEGRAM_ID)
    other = register_other(music_room_client, bot_user_headers)
    expected_read = 403 if role == UserStatus.FREE else 200
    for path in ("/users/", "/users/export", "/users/get_user", "/users/user_id"):
        response = music_room_client.get(path, headers=auth, params={"as_bot": True, "telegram_id": 2002})
        assert response.status_code == expected_read
    status = music_room_client.post(
        "/users/set_status", headers=auth, params={"as_bot": True, "telegram_id": 2002, "status": "senior"}
    )
    assert status.status_code == (200 if role == UserStatus.ADMIN else 403)
    other_view = music_room_client.get("/users/me", headers=bot_user_headers(2002)).json()
    assert other_view["status"] == ("senior" if role == UserStatus.ADMIN else "free")
    assert other_view["id"] == other["id"]
    # The removed query is absent from the runtime contract; unknown as_bot can never grant rights.
    schema = music_room_client.app.openapi()
    assert all(p["name"] != "as_bot" for p in schema["paths"]["/users/set_status"]["post"].get("parameters", []))


def test_non_admin_own_lookup_usage_and_conflicting_targets(music_room_client, registered_user, bot_user_headers):
    auth = bot_user_headers(REGISTERED_TELEGRAM_ID)
    other = register_other(music_room_client, bot_user_headers)
    for path in ("/users/user_id", "/users/get_user", "/auth/is_user_exists"):
        assert (
            music_room_client.get(path, headers=auth, params={"telegram_id": REGISTERED_TELEGRAM_ID}).status_code == 200
        )
        assert music_room_client.get(path, headers=auth, params={"telegram_id": 2002}).status_code == 403
        assert (
            music_room_client.get(
                path, headers=auth, params={"email": "guard-author@innopolis.university", "telegram_id": 2002}
            ).status_code
            == 403
        )
    assert (
        music_room_client.post(
            "/users/is_using_music_room",
            headers=auth,
            params={"telegram_id": REGISTERED_TELEGRAM_ID, "is_using_music_room": False},
        ).status_code
        == 200
    )
    assert music_room_client.get("/users/me", headers=auth).json()["is_using_music_room"] is False
    assert (
        music_room_client.post(
            "/users/is_using_music_room", headers=auth, params={"telegram_id": 2002, "is_using_music_room": False}
        ).status_code
        == 403
    )
    assert music_room_client.get("/users/me", headers=bot_user_headers(2002)).json()["id"] == other["id"]


@pytest.mark.parametrize("role", [UserStatus.LORD, UserStatus.ADMIN])
def test_ai_can_only_cancel_own_booking_even_as_privileged_actor(
    music_room_client, registered_user, make_service_token, bot_user_headers, role
):
    other = register_other(music_room_client, bot_user_headers)
    other_booking = music_room_client.post("/bookings/", headers=bot_user_headers(2002), json=booking_body()).json()
    assert other_booking["user_id"] == other["id"]
    set_role(music_room_client, registered_user["id"], role)
    ai = credentials(make_service_token)
    assert music_room_client.delete(f"/bookings/{other_booking['id']}", headers=ai).status_code == 403
    # An additional bot scope must not remove AI restrictions for this actor.
    unrelated = credentials(make_service_token, "music-room/ai-tools music-room/bot")
    assert music_room_client.delete(f"/bookings/{other_booking['id']}", headers=unrelated).status_code == 403
    own = music_room_client.post("/bookings/", headers=ai, json=booking_body(hour=12)).json()
    assert own["user_id"] == registered_user["id"]
    assert [b["id"] for b in music_room_client.get("/bookings/my_bookings", headers=ai).json()] == [own["id"]]
    assert music_room_client.delete(f"/bookings/{own['id']}", headers=ai).json() is True
    bot_cancel = music_room_client.delete(
        f"/bookings/{other_booking['id']}", headers=bot_user_headers(REGISTERED_TELEGRAM_ID)
    )
    assert bot_cancel.status_code == (200 if role == UserStatus.LORD else 403)


def test_ai_daily_occupancy_has_no_foreign_ids_or_contacts_and_does_not_mutate_user_projection(
    music_room_client, registered_user, make_service_token, bot_user_headers
):
    register_other(music_room_client, bot_user_headers)
    body = booking_body()
    foreign = music_room_client.post("/bookings/", headers=bot_user_headers(2002), json=body)
    assert foreign.status_code == 200
    auth = credentials(make_service_token)
    own = music_room_client.post("/bookings/", headers=auth, json=booking_body(hour=12)).json()
    params = {"date": body["time_start"][:10]}
    ai = music_room_client.get("/bookings/daily_bookings", params=params, headers=auth)
    assert ai.status_code == 200
    busy = next(booking for booking in ai.json() if booking["time_start"] == body["time_start"])
    assert set(busy) == {"time_start", "time_end"}
    assert "musician_2002" not in ai.text
    assert any(booking.get("id") == own["id"] for booking in ai.json())
    user_view = music_room_client.get("/bookings/daily_bookings", params=params)
    assert len(user_view.json()) == 2
    assert all("user_alias" in booking for booking in user_view.json())
    assert music_room_client.get("/bookings/form_schedule", headers=auth).status_code == 403
    assert (
        music_room_client.get(
            "/bookings/form_schedule",
            headers=bot_user_headers(REGISTERED_TELEGRAM_ID),
            params={"from_user_id": foreign.json()["user_id"]},
        ).status_code
        == 403
    )


@pytest.mark.parametrize("path", sorted(S2S_PATHS))
@pytest.mark.parametrize("scope", ["music-room/bot", "music-room/ai-tools", "users", "music-room", "events/s2s"])
def test_s2s_requires_exact_actorless_service_grant(music_room_client, make_service_token, path, scope):
    path = path.replace("{local_user_id}", "1")
    assert music_room_client.get(
        path,
        params={"email": "guard-author@innopolis.university"},
        headers=credentials(make_service_token, scope, actor=None),
    ).status_code == (403 if scope.startswith("music-room/") and ":" not in scope else 401)


def test_s2s_calendars_lookup_export_targets_and_wide_caller_independence(
    music_room_client, registered_user, make_service_token, bot_user_headers, caplog
):
    body = booking_body()
    assert (
        music_room_client.post("/bookings/", headers=bot_user_headers(REGISTERED_TELEGRAM_ID), json=body).status_code
        == 200
    )

    def token_headers(caller):
        return {"Authorization": f"Bearer {make_service_token('music-room/s2s', sub=caller)}"}

    personal_events = []
    for caller in ("schedule", "unrelated-test-caller"):
        auth = token_headers(caller)
        lookup = music_room_client.get("/s2s/users/user_id", headers=auth, params={"email": registered_user["email"]})
        assert lookup.json() == registered_user["id"]
        assert music_room_client.get("/s2s/users/user_id", headers=auth).status_code == 422
        assert music_room_client.get("/s2s/users/user_id", headers=auth, params={"email": "bad"}).status_code == 422
        for path in ("/s2s/music-room.ics", f"/s2s/users/{registered_user['id']}/bookings.ics"):
            response = music_room_client.get(path, headers=auth)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/calendar")
            events = Calendar.from_ical(response.content).walk("VEVENT")
            assert len(events) == 1
            personal_events.append(events[0])
        document = music_room_client.get("/s2s/users/export", headers=auth)
        assert document.status_code == 200
        assert document.headers["content-type"].startswith(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        assert document.headers["content-disposition"].endswith(".docx")
        with zipfile.ZipFile(io.BytesIO(document.content)) as archive:
            assert registered_user["name"].encode() in archive.read("word/document.xml")
        assert music_room_client.get("/users/", headers=auth).status_code == 403
        assert music_room_client.get("/music-room.ics", headers=auth).status_code == 403
        assert music_room_client.get(f"/users/{registered_user['id']}/bookings.ics", headers=auth).status_code == 403
    assert all(event["uid"] == personal_events[0]["uid"] for event in personal_events)
    assert '"operation": "/s2s/users/{local_user_id}/bookings.ics"' in caplog.text
    assert '"sub": "unrelated-test-caller"' in caplog.text
    for path in S2S_PATHS:
        auth = credentials(make_service_token, "music-room/s2s", actor=ACTOR)
        assert (
            music_room_client.get(
                path.replace("{local_user_id}", "1"), params={"email": registered_user["email"]}, headers=auth
            ).status_code
            == 403
        )


def test_own_user_and_s2s_calendars_share_builder_but_service_cannot_use_user_route(
    music_room_client, registered_user, make_user_token, bot_user_headers, s2s_headers
):
    assert (
        music_room_client.post(
            "/bookings/", headers=bot_user_headers(REGISTERED_TELEGRAM_ID), json=booking_body()
        ).status_code
        == 200
    )
    auth = {"Authorization": f"Bearer {make_user_token(ACTOR, registered_user['email'])}"}
    normal = music_room_client.get(f"/users/{registered_user['id']}/bookings.ics", headers=auth)
    machine = music_room_client.get(f"/s2s/users/{registered_user['id']}/bookings.ics", headers=s2s_headers)
    own_event = Calendar.from_ical(normal.content).walk("VEVENT")[0]
    service_event = Calendar.from_ical(machine.content).walk("VEVENT")[0]
    assert own_event["uid"] == service_event["uid"]
    assert own_event["dtstart"] == service_event["dtstart"]
    assert str(own_event["summary"]) == "Music room"
    assert music_room_client.get("/users/999/bookings.ics", headers=auth).status_code == 403
    assert music_room_client.get("/music-room.ics").status_code == 200


def test_conflicting_local_email_and_telegram_links_do_not_pick_first_match(
    music_room_client, registered_user, bot_user_headers
):
    async def create_conflict():
        async with music_room_client.app.state.sql_storage.sessionmaker.begin() as session:
            original = await session.get(User, registered_user["id"])
            assert original is not None
            original.telegram_id = 9988
            session.add(
                User(
                    email="other-email@innopolis.university",
                    telegram_id=REGISTERED_TELEGRAM_ID,
                    alias="other",
                    name="Other",
                    status="free",
                    is_using_music_room=True,
                )
            )

    music_room_client.portal.call(create_conflict)
    assert music_room_client.get("/users/me", headers=bot_user_headers(REGISTERED_TELEGRAM_ID)).status_code == 403


@pytest.mark.parametrize("scope", ["music-room/bot", "music-room/ai-tools"])
def test_self_booking_uses_real_limits_dates_and_no_foreign_query_actor(
    music_room_client, registered_user, make_service_token, scope
):
    auth = credentials(make_service_token, scope)
    created = music_room_client.post("/bookings/", headers=auth, params={"user_id": 9999}, json=booking_body())
    assert created.status_code == 200
    assert created.json()["user_id"] == registered_user["id"]
    assert music_room_client.post("/bookings/", headers=auth, json=booking_body()).status_code == 409
    assert music_room_client.post("/bookings/", headers=auth, json=booking_body(hour=12, duration=2)).status_code == 409
    assert music_room_client.post("/bookings/", headers=auth, json=booking_body(hour=6)).status_code == 403
    assert music_room_client.post("/bookings/", headers=auth, json=booking_body(day_offset=9)).status_code == 400
    remaining = music_room_client.get(
        "/users/me/remaining_daily_hours",
        headers=auth,
        params={"date": booking_body()["time_start"][:10], "user_id": 9999},
    )
    assert remaining.status_code == 200
    assert remaining.json() == pytest.approx(1)


def test_resolved_but_unregistered_actor_cannot_read_or_mutate_a_local_profile(
    music_room_client, registered_user, make_service_token
):
    auth = credentials(make_service_token, actor=OTHER)
    for path in (
        "/users/me",
        "/users/me/remaining_daily_hours",
        "/users/me/remaining_weekly_hours",
        "/bookings/my_bookings",
    ):
        assert music_room_client.get(path, headers=auth).status_code == 403
    assert music_room_client.post("/bookings/", headers=auth, json=booking_body()).status_code == 403


def test_metadata_exact_profiles_and_actual_generated_ai_s2s_binary_contract(
    music_room_client, registered_user, make_service_token, tmp_path, monkeypatch
):
    schema = music_room_client.app.openapi()
    marked = {
        (method, path): service_scopes(operation)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and service_scopes(operation)
    }
    assert {operation for operation, profiles in marked.items() if "music-room/ai-tools" in profiles} == AI_OPERATIONS
    assert {
        operation for operation, profiles in marked.items() if "music-room/bot" in profiles
    } == AI_OPERATIONS | BOT_ONLY
    assert {path for (method, path), profiles in marked.items() if "music-room/s2s" in profiles} == S2S_PATHS
    selected = select_service_operations("music_room", music_room_client.app)
    assert "/music-room.ics" not in selected["paths"]
    assert "/users/{user_id}/bookings.ics" not in selected["paths"]
    write_client(
        spec=client_schema("music_room", selected),
        package_dir=tmp_path / "music_contract_client",
        package_name="music_contract_client",
        client_name="MusicRoomClient",
        http_client="httpx",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    generated = importlib.import_module("music_contract_client")

    async def roundtrip():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=music_room_client.app)) as http:
            ai = generated.MusicRoomClient(
                http,
                "http://receiver",
                headers={"Authorization": "Bearer " + make_service_token("music-room/ai-tools", actor=ACTOR)},
            )
            me = await ai.users_get_me()
            assert me.id == registered_user["id"]
            assert await ai.users_get_remaining_daily_hours(date=moscow_today()) == pytest.approx(2)
            created = await ai.bookings_create_booking(generated.CreateBooking.model_validate(booking_body()))
            assert created.user_id == registered_user["id"]
            assert await ai.bookings_delete_booking(created.id) is True
            machine = generated.MusicRoomClient(
                http, "http://receiver", headers={"Authorization": "Bearer " + make_service_token("music-room/s2s")}
            )
            assert await machine.s2s_get_user_id(email=registered_user["email"]) == registered_user["id"]
            feed = await machine.s2s_get_music_room_ics()
            assert "BEGIN:VCALENDAR" in feed
            async with machine.stream_s2s_get_list_of_all_users() as export:
                content = b"".join([chunk async for chunk in export.iter_bytes()])
                assert content.startswith(b"PK")
                assert export.filename.endswith(".docx")

    music_room_client.portal.call(roundtrip)
