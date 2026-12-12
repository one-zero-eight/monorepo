"""Signed HTTP policies and real booking business/repository checks over fake EWS."""

import datetime as dtm
import importlib
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock

import exchangelib
import exchangelib.errors
import httpx
import pytest
from httpxgen.io import write_client
from joserfc import jwt

from scripts.generate_clients import client_schema
from scripts.service_openapi import select_service_operations
from src.auth.scopes import ACCOUNTS_ID_HEADER
from src.common_config import ServiceToServiceSettings
from src.room_booking.modules.bookings import operations
from src.room_booking.modules.bookings import routes as booking_routes
from src.room_booking.modules.rooms import routes as room_routes
from tests.auth_contract import service_scopes

ACTOR = "507f1f77bcf86cd799439011"
OTHER = "507f1f77bcf86cd799439012"
EMAIL = "guard-author@innopolis.university"
OTHER_EMAIL = "guard-other@innopolis.university"

AI_OPERATIONS = {
    ("GET", "/rooms/"),
    ("GET", "/rooms/my-access-list"),
    ("GET", "/bookings/"),
    ("GET", "/bookings/my"),
    ("GET", "/room/{id}/can-book"),
    ("GET", "/bookings/{outlook_booking_id}"),
    ("POST", "/bookings/"),
    ("DELETE", "/bookings/{outlook_booking_id}"),
}
S2S_OPERATIONS = [
    ("GET", "/s2s/rooms/"),
    ("GET", "/s2s/bookings/"),
    ("GET", f"/s2s/user/{ACTOR}/bookings"),
    ("GET", "/s2s/room/3.1/can-book"),
    ("POST", "/s2s/bookings/"),
    ("PATCH", "/s2s/bookings/item-1"),
    ("DELETE", "/s2s/bookings/item-1"),
    ("GET", "/s2s/bmp/bookings"),
    ("POST", "/s2s/bmp/bookings"),
    ("POST", "/s2s/bmp/bookings/status"),
    ("POST", "/s2s/bmp/bookings/update"),
    ("POST", "/s2s/bmp/bookings/delete"),
    ("POST", "/s2s/bmp/bookings/released"),
]


def headers(make_service_token, scope="room-booking/ai-tools", actor=ACTOR):
    return {"Authorization": f"Bearer {make_service_token(scope, actor=actor)}"}


def slot():
    start = (dtm.datetime.now(dtm.UTC) + dtm.timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
    return start, start + dtm.timedelta(hours=1)


def create_body(**changes):
    start, end = slot()
    return {
        "room_id": "3.1",
        "title": "Own meeting",
        "start": start.isoformat(),
        "end": end.isoformat(),
        "participant_emails": [],
        **changes,
    }


@pytest.fixture
def receiver(room_booking_client):
    portal = room_booking_client.portal
    assert portal is not None
    portal.call(room_booking_client.app.state.inh_accounts.aclose)
    yield room_booking_client
    portal.call(room_booking_client.app.state.inh_accounts.aclose)


@pytest.fixture
def ews(exchange_boundary, monkeypatch):
    """Use the real repository/cache/single-flight and fake only EWS folder/item IO."""
    boundary = exchange_boundary
    monkeypatch.setattr(operations, "exchange_booking_repository", boundary.repo)
    monkeypatch.setattr(booking_routes, "exchange_booking_repository", boundary.repo)
    monkeypatch.setattr(room_routes, "exchange_booking_repository", boundary.repo)
    boundary.item.start, boundary.item.end = slot()
    boundary.item.required_attendees = [exchangelib.Attendee(mailbox=exchangelib.Mailbox(email_address=EMAIL))]
    boundary.item.location = f"{boundary.room.title} ({EMAIL})"
    boundary.items = {boundary.item.id: boundary.item}

    def get(**kwargs):
        item = boundary.items.get(kwargs["id"])
        if item is None:
            raise exchangelib.errors.ErrorItemNotFound("fixture: item missing")
        return item

    boundary.calendar.get.side_effect = get
    boundary.repo.account.root.get.side_effect = get
    boundary.calendar.view.return_value.only.side_effect = lambda *args: list(boundary.items.values())
    boundary.repo.account.protocol = MagicMock()
    boundary.repo.account.protocol.get_free_busy_info.return_value = [
        SimpleNamespace(view_type="Detailed", calendar_events=[])
    ]
    monkeypatch.setattr(exchangelib.Account, "fetch", lambda self, ids: [])

    def save(item, **kwargs):
        item.id = item.id or f"created-{len(boundary.writes)}"
        for field in ("required_attendees", "resources"):
            attendees = deepcopy(getattr(item, field) or [])
            for attendee in attendees:
                if attendee.mailbox.email_address == boundary.room.resource_email:
                    attendee.response_type = "Accept"
                    attendee.last_response_time = exchangelib.EWSDateTime.now(tz=exchangelib.EWSTimeZone("UTC"))
            setattr(item, field, attendees)
        boundary.items[item.id] = item
        boundary.writes.append(("save", item.id, kwargs))
        return item

    monkeypatch.setattr(exchangelib.CalendarItem, "save", save)
    return boundary


@pytest.mark.parametrize("method,path", S2S_OPERATIONS)
@pytest.mark.parametrize(
    "scope", ["users", "room-booking/ai-tools", "events/s2s", "room-booking/s2s:me", f"room-booking/s2s:{ACTOR}"]
)
def test_every_s2s_operation_rejects_nonmatching_or_bound_grants(receiver, make_service_token, method, path, scope):
    response = receiver.request(method, path, headers=headers(make_service_token, scope, None), json=[])
    assert response.status_code == (403 if scope.startswith("room-booking/") and ":" not in scope else 401)


@pytest.mark.parametrize("method,path", S2S_OPERATIONS)
def test_every_s2s_operation_rejects_user_and_bound_credentials(
    receiver, user_headers, make_service_token, method, path
):
    assert receiver.request(method, path, headers=user_headers, json=[]).status_code == 403
    response = receiver.request(method, path, headers=headers(make_service_token, "room-booking/s2s"), json=[])
    assert response.status_code == 403


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/rooms/"),
        ("GET", "/bookings/"),
        ("GET", "/bookings/my"),
        ("GET", "/room/3.1/can-book"),
        ("POST", "/bookings/"),
        ("DELETE", "/bookings/item-1"),
    ],
)
def test_s2s_grant_never_opens_ordinary_ai_operations(receiver, make_service_token, method, path):
    response = receiver.request(method, path, headers=headers(make_service_token, "room-booking/s2s"), json={})
    assert response.status_code == 403


@pytest.mark.parametrize(
    "method,path", [("GET", "/bmp/bookings"), ("POST", "/bmp/bookings"), ("GET", f"/user/{ACTOR}/bookings")]
)
def test_old_machine_urls_are_removed(receiver, service_headers, method, path):
    assert receiver.request(method, path, headers=service_headers).status_code == 404


@pytest.mark.parametrize("path", ["/rooms/", "/s2s/rooms/", "/s2s/bmp/bookings"])
def test_old_pairwise_key_is_not_a_credential(receiver, path):
    assert receiver.get(path, headers={"Authorization": "Bearer test-room-booking-api-key"}).status_code == 401


@pytest.mark.parametrize(
    "scope,actor,status",
    [
        ("room-booking/ai-tools", None, 403),
        ("room-booking/ai-tools:me", None, 401),
    ],
)
def test_receiver_resolves_exact_signed_actors(receiver, make_service_token, scope, actor, status):
    assert receiver.get("/rooms/", headers=headers(make_service_token, scope, actor)).status_code == status


def test_actor_headers_neither_override_users_nor_supply_missing_actors(receiver, user_headers, make_service_token):
    assert receiver.get("/rooms/", headers={**user_headers, ACCOUNTS_ID_HEADER: ACTOR}).status_code == 200
    assert (
        receiver.get(
            "/rooms/", headers={**headers(make_service_token, actor=None), "X-Telegram-User-Id": "1001"}
        ).status_code
        == 403
    )


def test_ai_occupancy_redacts_unrelated_data_without_poisoning_cached_user_or_machine_views(
    receiver, ews, make_service_token, user_headers, service_headers
):
    parameters = {"room_id": "3.1", "start": ews.item.start.isoformat(), "end": ews.item.end.isoformat()}
    ews.item.subject = "Private research meeting"
    ews.item.categories = ["Private category"]
    response = receiver.get("/bookings/", params=parameters, headers=headers(make_service_token, actor=OTHER))
    assert response.status_code == 200
    busy = response.json()[0]
    assert busy["title"] == "Busy"
    assert busy["attendees"] is None
    assert busy["outlook_booking_id"] is None
    assert busy["outlook_entry_id"] is None
    assert busy["organizer_mailbox"] is None
    assert busy["categories"] is None
    assert busy["uid"] is None
    assert EMAIL not in str(busy)
    machine = receiver.get("/s2s/bookings/", params=parameters, headers=service_headers)
    assert machine.status_code == 200
    assert machine.json()[0]["title"] == "Private research meeting"
    assert machine.json()[0]["related_to_me"] is None
    ordinary = receiver.get("/bookings/", params=parameters, headers=user_headers)
    assert ordinary.status_code == 200
    assert ordinary.json()[0]["title"] == "Private research meeting"


def test_ai_exact_booking_read_and_own_list_use_actor_permission(receiver, ews, make_service_token):
    own = receiver.get("/bookings/item-1", headers=headers(make_service_token))
    assert own.status_code == 200
    assert own.json()["related_to_me"] is True
    assert receiver.get("/bookings/item-1", headers=headers(make_service_token, actor=OTHER)).status_code == 403
    response = receiver.get(
        "/bookings/my",
        headers=headers(make_service_token),
        params={"start": ews.item.start.isoformat(), "end": ews.item.end.isoformat()},
    )
    assert response.status_code == 200
    assert response.json()[0]["related_to_me"] is True


def test_four_s2s_actor_queries_are_required_typed_and_do_not_accept_headers(receiver, service_headers):
    for method, path in [
        ("GET", "/s2s/room/3.1/can-book"),
        ("POST", "/s2s/bookings/"),
        ("PATCH", "/s2s/bookings/item-1"),
        ("DELETE", "/s2s/bookings/item-1"),
    ]:
        assert receiver.request(method, path, headers=service_headers, json={}).status_code == 422
        assert (
            receiver.request(
                method, path, headers=service_headers, params={"actor_user_id": "not-an-accounts-id"}, json={}
            ).status_code
            == 422
        )


def test_s2s_can_book_and_creation_share_normal_rules(receiver, ews, service_headers):
    body = create_body()
    parameters = {"actor_user_id": ACTOR, "start": body["start"], "end": body["end"]}
    allowed = receiver.get("/s2s/room/3.1/can-book", params=parameters, headers=service_headers)
    assert allowed.status_code == 200
    assert allowed.json()["can_book"] is True
    response = receiver.post("/s2s/bookings/", params={"actor_user_id": ACTOR}, headers=service_headers, json=body)
    assert response.status_code == 200
    assert response.json()["related_to_me"] is True
    assert len(ews.writes) == 1
    assert ews.items[response.json()["outlook_booking_id"]].location == f"{ews.room.title} ({EMAIL})"
    denied = receiver.post(
        "/s2s/bookings/", params={"actor_user_id": ACTOR}, headers=service_headers, json=create_body(room_id="107")
    )
    assert denied.status_code == 403
    assert len(ews.writes) == 1


def test_s2s_mutations_preserve_participant_checks_and_path_ids(receiver, ews, service_headers):
    patch = {"title": "Renamed", "start": None, "end": None}
    for method in ("PATCH", "DELETE"):
        response = receiver.request(
            method, "/s2s/bookings/item-1", headers=service_headers, params={"actor_user_id": OTHER}, json=patch
        )
        assert response.status_code == 403
    assert ews.writes == []
    response = receiver.patch(
        "/s2s/bookings/item-1", headers=service_headers, params={"actor_user_id": ACTOR}, json=patch
    )
    assert response.status_code == 200
    assert response.json()["title"] == "Renamed"
    ews.item.id = "item/with/slashes"
    ews.items[ews.item.id] = ews.item
    canceled = receiver.delete(
        "/s2s/bookings/item/with/slashes", headers=service_headers, params={"actor_user_id": ACTOR}
    )
    assert canceled.status_code == 200
    assert ews.writes[-1][0] == "item/with/slashes"


def test_ai_cannot_cancel_another_authors_booking_even_as_admin_participant(
    receiver, ews, make_service_token, make_user_token, inh_accounts_mock_users, monkeypatch
):
    admin = deepcopy(inh_accounts_mock_users[OTHER])
    admin["innohassle_admin"] = True
    monkeypatch.setitem(inh_accounts_mock_users, OTHER, admin)
    user_auth = {"Authorization": f"Bearer {make_user_token(OTHER, OTHER_EMAIL)}"}
    assert receiver.get("/rooms/all-access-lists", headers=user_auth).status_code == 200
    assert receiver.get("/rooms/all-access-lists", headers=headers(make_service_token, actor=OTHER)).status_code == 403
    ews.item.required_attendees.append(exchangelib.Attendee(mailbox=exchangelib.Mailbox(email_address=OTHER_EMAIL)))
    response = receiver.delete("/bookings/item-1", headers=headers(make_service_token, actor=OTHER))
    assert response.status_code == 403
    assert ews.writes == []
    assert receiver.delete("/bookings/item-1", headers=headers(make_service_token)).status_code == 200
    assert len(ews.writes) == 1


@pytest.mark.parametrize("profile", ["room-booking/ai-tools", "room-booking/s2s"])
def test_successful_save_with_failed_confirmation_retains_identity_without_resending(
    receiver, ews, make_service_token, profile
):
    ews.calendar.get.side_effect = exchangelib.errors.ErrorAccessDenied("fixture response unavailable")
    auth = headers(make_service_token, profile, ACTOR if profile.endswith("/ai-tools") else None)
    path = "/bookings/" if profile.endswith("/ai-tools") else "/s2s/bookings/"
    response = receiver.post(path, headers=auth, params={"actor_user_id": ACTOR}, json=create_body())
    assert response.status_code == 200
    assert response.json()["outlook_booking_id"] == "created-0"
    assert response.json()["room_response"] == "Unknown"
    assert "Reconcile before retrying" in response.json()["message_body"]
    assert len(ews.writes) == 1


def test_timeout_during_save_is_not_retried(receiver, ews, service_headers, monkeypatch):
    def uncertain_save(item, **kwargs):
        ews.writes.append(("uncertain-save", kwargs))
        raise TimeoutError("fixture: outcome unknown")

    monkeypatch.setattr(exchangelib.CalendarItem, "save", uncertain_save)
    response = receiver.post(
        "/s2s/bookings/", headers=service_headers, params={"actor_user_id": ACTOR}, json=create_body()
    )
    assert response.status_code == 500
    assert len(ews.writes) == 1


@pytest.mark.parametrize("mismatch", [False, True])
def test_explicit_actor_must_exist_and_match_accounts(
    receiver, service_headers, inh_accounts_mock_users, monkeypatch, mismatch
):
    actor_id = ACTOR if mismatch else "507f1f77bcf86cd799439013"
    if mismatch:
        monkeypatch.setitem(inh_accounts_mock_users, ACTOR, deepcopy(inh_accounts_mock_users[OTHER]))
    body = create_body()
    response = receiver.get(
        "/s2s/room/3.1/can-book",
        headers=service_headers,
        params={"actor_user_id": actor_id, "start": body["start"], "end": body["end"]},
    )
    assert response.status_code == 403


def test_service_calendar_feed_keeps_explicit_target_and_date_contract(receiver, ews, service_headers):
    params = {"start": ews.item.start.isoformat(), "end": ews.item.end.isoformat()}
    own = receiver.get(f"/s2s/user/{ACTOR}/bookings", headers=service_headers, params=params)
    assert own.status_code == 200
    assert own.json()[0]["related_to_me"] is True
    assert own.json()[0]["outlook_booking_id"] == "item-1"
    other = receiver.get(f"/s2s/user/{OTHER}/bookings", headers=service_headers, params=params)
    assert other.status_code == 200
    assert other.json() == []
    params["end"] = params["start"]
    assert receiver.get(f"/s2s/user/{ACTOR}/bookings", headers=service_headers, params=params).status_code == 400


def test_ai_creation_has_normal_room_and_recurrence_rules(receiver, ews, make_service_token):
    response = receiver.post("/bookings/", headers=headers(make_service_token), json=create_body())
    assert response.status_code == 200
    assert response.json()["related_to_me"] is True
    assert len(ews.writes) == 1
    assert (
        receiver.post("/bookings/", headers=headers(make_service_token), json=create_body(room_id="107")).status_code
        == 403
    )
    body = create_body()
    body["end"] = body["start"]
    assert receiver.post("/bookings/", headers=headers(make_service_token), json=body).status_code == 400
    body = create_body(
        recurrence={"kind": "weekly_until", "weekday": "monday", "start_date": "2026-01-01", "until_date": "2028-01-01"}
    )
    assert receiver.post("/bookings/", headers=headers(make_service_token), json=body).status_code == 403
    assert len(ews.writes) == 1
    booking_id = response.json()["outlook_booking_id"]
    assert receiver.delete(f"/bookings/{booking_id}", headers=headers(make_service_token)).status_code == 200
    assert len(ews.writes) == 2


@pytest.mark.parametrize(
    "method,path",
    [
        ("PATCH", "/bookings/item-1"),
        ("GET", "/rooms/all-access-lists"),
        ("GET", "/room/3.1/bookings"),
        ("GET", "/room/3.1"),
        ("GET", "/bookings/by-entry-id/entry"),
        ("DELETE", "/bookings/by-entry-id/entry"),
        ("GET", "/bookings/item-1/get-attendee-details"),
    ],
)
def test_ai_has_no_adjacent_admin_room_tv_entry_or_patch_authority(receiver, make_service_token, method, path):
    response = receiver.request(method, path, headers=headers(make_service_token), json={})
    assert response.status_code in {401, 403}


def sign_room_token(internal_signing_key, **claims):
    now = int(dtm.datetime.now(dtm.UTC).timestamp())
    return jwt.encode(
        {"alg": "Ed25519", "kid": internal_signing_key.kid},
        {
            "typ": "tv",
            "iss": "innohassle-internal-dev",
            "iat": now,
            "room_id": "3.1",
            "aud": "room-booking",
            "exp": now + 3600,
            **claims,
        },
        internal_signing_key,
        algorithms=["Ed25519"],
    )


def test_signed_room_tv_read_is_preserved_and_actor_headers_are_ignored(receiver, ews, internal_signing_key):
    token = sign_room_token(internal_signing_key)
    auth = {"Authorization": f"Bearer {token}"}
    params = {"start": ews.item.start.isoformat(), "end": ews.item.end.isoformat()}
    response = receiver.get("/room/3.1/bookings", headers=auth, params=params)
    assert response.status_code == 200
    assert response.json()[0]["related_to_me"] is None
    assert (
        receiver.get("/room/3.1/bookings", headers={**auth, ACCOUNTS_ID_HEADER: ACTOR}, params=params).status_code
        == 200
    )
    assert receiver.get("/s2s/rooms/", headers=auth).status_code == 403


@pytest.mark.parametrize(
    "claims",
    [{"scope": "room-booking/s2s", "sub": "machine"}, {"uid": ACTOR, "email": EMAIL}, {"exp": 1}, {"aud": "other"}],
)
def test_room_tv_audience_never_turns_mixed_service_user_or_expired_claims_into_room_authority(
    receiver, internal_signing_key, claims
):
    token = sign_room_token(internal_signing_key, **claims)
    assert receiver.get("/room/3.1/bookings", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_runtime_metadata_and_strict_selection_match_exact_inventory(receiver):
    schema = receiver.app.openapi()
    marked = {
        (method.upper(), path): service_scopes(operation)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and service_scopes(operation)
    }
    assert {key for key, profiles in marked.items() if profiles == ["room-booking/ai-tools"]} == AI_OPERATIONS
    assert len([profiles for profiles in marked.values() if profiles == ["room-booking/s2s"]]) == 13
    selected = select_service_operations("room_booking", receiver.app)
    assert (
        sum(method in {"get", "post", "patch", "delete"} for item in selected["paths"].values() for method in item)
        == 21
    )
    for path, method in [
        ("/s2s/room/{id}/can-book", "get"),
        ("/s2s/bookings/", "post"),
        ("/s2s/bookings/{outlook_booking_id}", "patch"),
        ("/s2s/bookings/{outlook_booking_id}", "delete"),
    ]:
        actor = next(
            parameter
            for parameter in selected["paths"][path][method]["parameters"]
            if parameter["name"] == "actor_user_id"
        )
        assert actor["in"] == "query"
        assert actor["required"] is True
        assert actor["schema"]["type"] == "string"
        assert actor["schema"]["pattern"] == "^[0-9a-f]{24}$"


def test_actual_runtime_selected_client_imports_and_sends_typed_actor_query(
    receiver, make_service_token, tmp_path, monkeypatch
):
    schema = client_schema("room_booking", select_service_operations("room_booking", receiver.app))
    write_client(
        spec=schema,
        package_dir=tmp_path / "room_contract_client",
        package_name="room_contract_client",
        client_name="RoomBookingClient",
        http_client="httpx",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    client_type = importlib.import_module("room_contract_client").RoomBookingClient
    for forbidden in (
        "bookings_update_booking",
        "rooms_all_access_lists",
        "bookings_get_attendee_details",
        "bookings_get_booking_by_entry_id",
    ):
        assert not hasattr(client_type, forbidden)

    async def roundtrip() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=receiver.app)) as http:
            client = client_type(
                http, "http://test", headers={"Authorization": "Bearer " + make_service_token("room-booking/s2s")}
            )
            start, end = slot()
            allowed = await client.room_booking_s2s_can_book(id="3.1", actor_user_id=ACTOR, start=start, end=end)
            assert allowed.can_book is True
            assert any(room.id == "107" for room in await client.room_booking_s2s_rooms(include_red=True))

    receiver.portal.call(roundtrip)


def test_when2meet_process_client_reaches_actual_receiver_without_forwarding_user_jwt(
    receiver, ews, make_internal_token, monkeypatch, caller_accounts
):
    from fastapi import HTTPException
    from pydantic import SecretStr

    from src.clients.room_booking import CreateBookingRequest
    from src.when2meet.modules.events import routes as sender

    token = make_internal_token("room-booking", scope="room-booking/s2s", act_sub="all", sub="when2meet-process")
    monkeypatch.setattr(
        sender.settings,
        "room_booking_integration",
        ServiceToServiceSettings(api_url="http://receiver", local_token=SecretStr(token)),
    )

    async def roundtrip() -> None:
        monkeypatch.setattr(sender, "room_booking_transport", sender._RoomBookingTransport())
        sender.room_booking_transport.start(caller_accounts, transport=httpx.ASGITransport(app=receiver.app))
        try:
            start, end = slot()
            assert (await sender._get_room_can_book("3.1", start, end, ACTOR)).can_book is True
            created = await sender._room_booking_post(CreateBookingRequest.model_validate(create_body()), ACTOR)
            assert created.outlook_booking_id is not None
            with pytest.raises(HTTPException) as error:
                await sender._room_booking_delete(created.outlook_booking_id, OTHER)
            assert error.value.status_code == 403
            await sender._room_booking_delete(created.outlook_booking_id, ACTOR)
        finally:
            await sender.room_booking_transport.aclose()

    receiver.portal.call(roundtrip)
    assert len(ews.writes) == 2


def test_s2s_audit_logs_caller_and_operation_without_credentials(receiver, make_service_token, caplog):
    body = create_body()
    token = make_service_token("room-booking/s2s", sub="arbitrary-display-client")
    response = receiver.get(
        "/s2s/room/3.1/can-book",
        params={"actor_user_id": ACTOR, "start": body["start"], "end": body["end"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert '"sub": "arbitrary-display-client"' in caplog.text
    assert '"operation": "/s2s/room/{id}/can-book"' in caplog.text
    assert token not in caplog.text
