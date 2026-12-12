"""Service access to booking permissions and calendar feeds."""

import datetime as dtm
import importlib
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock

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

ACTOR = "507f1f77bcf86cd799439011"
OTHER = "507f1f77bcf86cd799439012"
EMAIL = "guard-author@innopolis.university"
OTHER_EMAIL = "guard-other@innopolis.university"
BOOK_FOR_USER = "room-booking/book-for-user"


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


@pytest.mark.parametrize(
    "method,path", [("GET", "/bmp/bookings"), ("POST", "/bmp/bookings"), ("GET", f"/user/{ACTOR}/bookings")]
)
def test_old_machine_urls_are_removed(receiver, service_headers, method, path):
    assert receiver.request(method, path, headers=service_headers).status_code == 404


@pytest.mark.parametrize("path", ["/rooms/", "/s2s/bmp/bookings"])
def test_old_pairwise_key_is_not_a_credential(receiver, path):
    assert receiver.get(path, headers={"Authorization": "Bearer test-room-booking-api-key"}).status_code == 401


def test_ai_reads_the_same_bookings_as_the_actor(
    receiver, ews, make_service_token, auth_header_factory, service_headers
):
    parameters = {"room_id": "3.1", "start": ews.item.start.isoformat(), "end": ews.item.end.isoformat()}
    ews.item.subject = "Private research meeting"
    ews.item.categories = ["Private category"]
    response = receiver.get("/bookings/", params=parameters, headers=headers(make_service_token, actor=OTHER))
    assert response.status_code == 200
    ordinary = receiver.get("/bookings/", params=parameters, headers=auth_header_factory(OTHER, OTHER_EMAIL))
    assert response.json() == ordinary.json()
    booking = response.json()[0]
    assert booking["title"] == "Private research meeting"
    assert booking["outlook_booking_id"] == "item-1"
    assert booking["related_to_me"] is False
    assert EMAIL in {attendee["email"] for attendee in booking["attendees"]}
    machine = receiver.get("/bookings/", params=parameters, headers=service_headers)
    assert machine.status_code == 200
    assert machine.json()[0]["title"] == "Private research meeting"
    assert machine.json()[0]["related_to_me"] is None


def test_ai_exact_booking_read_and_own_list_use_actor_permission(receiver, ews, make_service_token):
    own = receiver.get("/bookings/item-1", headers=headers(make_service_token))
    assert own.status_code == 200
    assert own.json()["related_to_me"] is True
    other = receiver.get("/bookings/item-1", headers=headers(make_service_token, actor=OTHER))
    assert other.status_code == 200
    assert other.json() == {**own.json(), "related_to_me": False, "checked_at": ANY}
    response = receiver.get(
        "/bookings/my",
        headers=headers(make_service_token),
        params={"start": ews.item.start.isoformat(), "end": ews.item.end.isoformat()},
    )
    assert response.status_code == 200
    assert response.json()[0]["related_to_me"] is True


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/room/3.1/can-book"),
        ("POST", "/bookings/"),
        ("PATCH", "/bookings/item-1"),
        ("DELETE", "/bookings/item-1"),
    ],
)
def test_booking_changes_require_a_signed_actor(receiver, service_headers, make_service_token, method, path):
    for auth in (service_headers, headers(make_service_token, BOOK_FOR_USER, None)):
        response = receiver.request(
            method, path, headers={**auth, ACCOUNTS_ID_HEADER: ACTOR}, params={"actor_user_id": ACTOR}, json={}
        )
        assert response.status_code == 403
    assert receiver.request(method, "/s2s" + path, headers=service_headers, json={}).status_code == 404


def test_delegated_creation_uses_signed_identity_and_normal_room_rules(receiver, ews, make_service_token):
    auth = headers(make_service_token, BOOK_FOR_USER)
    body = create_body()
    parameters = {"start": body["start"], "end": body["end"]}
    allowed = receiver.get("/room/3.1/can-book", params=parameters, headers=auth)
    assert allowed.status_code == 200
    assert allowed.json()["can_book"] is True
    response = receiver.post(
        "/bookings/", params={"actor_user_id": OTHER}, headers={**auth, ACCOUNTS_ID_HEADER: OTHER}, json=body
    )
    assert response.status_code == 200
    assert response.json()["related_to_me"] is True
    assert ews.items[response.json()["outlook_booking_id"]].location == f"{ews.room.title} ({EMAIL})"
    denied = receiver.post("/bookings/", headers=auth, json=create_body(room_id="107"))
    assert denied.status_code == 403
    assert len(ews.writes) == 1


def test_delegated_mutations_preserve_participant_checks_and_path_ids(receiver, ews, make_service_token):
    auth = headers(make_service_token, BOOK_FOR_USER)
    patch = {"title": "Renamed", "start": None, "end": None}
    for method in ("PATCH", "DELETE"):
        response = receiver.request(
            method, "/bookings/item-1", headers=headers(make_service_token, BOOK_FOR_USER, OTHER), json=patch
        )
        assert response.status_code == 403
    assert ews.writes == []
    response = receiver.patch("/bookings/item-1", headers=auth, json=patch)
    assert response.status_code == 200
    assert response.json()["title"] == "Renamed"
    ews.item.id = "item/with/slashes"
    ews.items[ews.item.id] = ews.item
    canceled = receiver.delete("/bookings/item/with/slashes", headers=auth)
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


@pytest.mark.parametrize("profile", ["room-booking/ai-tools", BOOK_FOR_USER])
def test_successful_save_with_failed_confirmation_retains_identity_without_resending(
    receiver, ews, make_service_token, profile
):
    ews.calendar.get.side_effect = exchangelib.errors.ErrorAccessDenied("fixture response unavailable")
    response = receiver.post("/bookings/", headers=headers(make_service_token, profile), json=create_body())
    assert response.status_code == 200
    assert response.json()["outlook_booking_id"] == "created-0"
    assert response.json()["room_response"] == "Unknown"
    assert "Reconcile before retrying" in response.json()["message_body"]
    assert len(ews.writes) == 1


def test_timeout_during_save_is_not_retried(receiver, ews, make_service_token, monkeypatch):
    def uncertain_save(item, **kwargs):
        ews.writes.append(("uncertain-save", kwargs))
        raise TimeoutError("fixture: outcome unknown")

    monkeypatch.setattr(exchangelib.CalendarItem, "save", uncertain_save)
    response = receiver.post("/bookings/", headers=headers(make_service_token, BOOK_FOR_USER), json=create_body())
    assert response.status_code == 500
    assert len(ews.writes) == 1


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
    assert receiver.get("/rooms/", headers=auth).status_code == 403


@pytest.mark.parametrize(
    "claims",
    [{"scope": "room-booking/s2s", "sub": "machine"}, {"uid": ACTOR, "email": EMAIL}, {"exp": 1}, {"aud": "other"}],
)
def test_room_tv_audience_never_turns_mixed_service_user_or_expired_claims_into_room_authority(
    receiver, internal_signing_key, claims
):
    token = sign_room_token(internal_signing_key, **claims)
    assert receiver.get("/room/3.1/bookings", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_booking_operations_describe_gateway_identity_not_query_parameters(receiver):
    selected = select_service_operations("room_booking", receiver.app)
    for path, method in [
        ("/room/{id}/can-book", "get"),
        ("/bookings/", "post"),
        ("/bookings/{outlook_booking_id}", "patch"),
        ("/bookings/{outlook_booking_id}", "delete"),
    ]:
        op = selected["paths"][path][method]
        assert f"ServiceJWT({BOOK_FOR_USER}, act_sub=uid)" in op["x-accepts"]
        assert not any(p["name"] == "actor_user_id" for p in op["parameters"])
        actor = next(p for p in op["parameters"] if p["name"] == ACCOUNTS_ID_HEADER)
        assert actor["in"] == "header" and not actor["required"]
        assert actor["schema"]["pattern"] == "^[0-9a-f]{24}$"


def test_generated_client_uses_signed_actor(receiver, make_service_token, tmp_path, monkeypatch):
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
        "rooms_all_access_lists",
        "bookings_get_attendee_details",
        "bookings_get_booking_by_entry_id",
    ):
        assert not hasattr(client_type, forbidden)

    async def roundtrip() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=receiver.app)) as http:
            client = client_type(
                http,
                "http://test",
                headers={"Authorization": "Bearer " + make_service_token(BOOK_FOR_USER, actor=ACTOR)},
            )
            start, end = slot()
            allowed = await client.rooms_room_can_book_route(id="3.1", start=start, end=end)
            assert allowed.can_book is True
            assert any(room.id == "107" for room in await client.rooms_rooms(include_red=True))

    receiver.portal.call(roundtrip)


def test_when2meet_uses_gateway_actor_for_booking_changes(
    receiver, ews, make_internal_token, caller_accounts, inh_accounts_mock_users
):
    from fastapi import HTTPException

    from src.auth.service_to_service import service_client
    from src.clients.room_booking import CreateBookingRequest, RoomBookingClient
    from src.when2meet.room_booking import RoomBookings
    from tests.gateway_boundary import gateway_transport

    async def roundtrip():
        transport = gateway_transport(
            receiver.app, "room-booking", {"test-token": BOOK_FOR_USER}, inh_accounts_mock_users, make_internal_token
        )
        async with service_client(
            caller_accounts, ServiceToServiceSettings(), "room-booking", RoomBookingClient, transport=transport
        ) as client:
            rooms = RoomBookings(client, ACTOR)
            start, end = slot()
            assert (await rooms.can_book("3.1", start, end)).can_book
            created = await rooms.create(CreateBookingRequest.model_validate(create_body()))
            assert created.outlook_booking_id is not None
            with pytest.raises(HTTPException) as error:
                await RoomBookings(client, OTHER).cancel(created.outlook_booking_id)
            assert error.value.status_code == 403
            await rooms.cancel(created.outlook_booking_id)

    receiver.portal.call(roundtrip)
    assert len(ews.writes) == 2


def test_local_meeting_booking_requires_the_signed_owner(
    receiver, ews, make_internal_token, caller_accounts, internal_signing_key
):
    from fastapi import HTTPException
    from pydantic import SecretStr

    from src.auth.service_to_service import service_client
    from src.clients.room_booking import CreateBookingRequest, RoomBookingClient
    from src.when2meet.room_booking import RoomBookings

    caller_accounts.key_set = {"keys": [internal_signing_key.as_dict(private=False)]}
    token = make_internal_token("room-booking", uid=ACTOR, email=EMAIL, roles=["student"])
    target = ServiceToServiceSettings(api_url="http://receiver", local_token=SecretStr(token))

    async def roundtrip():
        async with service_client(
            caller_accounts, target, "room-booking", RoomBookingClient, transport=httpx.ASGITransport(app=receiver.app)
        ) as client:
            request = CreateBookingRequest.model_validate(create_body())
            with pytest.raises(HTTPException) as error:
                await RoomBookings(client, OTHER).create(request)
            assert error.value.status_code == 502
            assert not ews.writes
            await RoomBookings(client, ACTOR).create(request)

    receiver.portal.call(roundtrip)
    assert len(ews.writes) == 1


def test_booking_audit_logs_caller_and_operation_without_credentials(receiver, make_service_token, caplog):
    body = create_body()
    token = make_service_token(BOOK_FOR_USER, actor=ACTOR, sub="arbitrary-display-client")
    response = receiver.get(
        "/room/3.1/can-book",
        params={"start": body["start"], "end": body["end"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert '"sub": "arbitrary-display-client"' in caplog.text
    assert '"operation": "/room/{id}/can-book"' in caplog.text
    assert token not in caplog.text
