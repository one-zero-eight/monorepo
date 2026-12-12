"""Signed AI profiles over actual meeting state, shared references and ownership."""

import datetime as dtm

import httpx
import pytest
import respx

from scripts.service_openapi import select_service_operations
from src.auth.scopes import ACCOUNTS_ID_HEADER
from src.when2meet.mongo import Event
from tests.auth_contract import service_scopes

ACTOR = "507f1f77bcf86cd799439011"
OTHER = "507f1f77bcf86cd799439012"
PREFIX = "/api/v0"
AI_OPERATIONS = {
    ("get", "/meetings/"),
    ("get", "/meetings/participating"),
    ("get", "/meetings/{meeting_ref}"),
    ("post", "/meetings/"),
    ("put", "/meetings/{meeting_ref}/participants"),
}


def credentials(make_service_token, scope="when2meet/ai-tools", actor=ACTOR):
    return {"Authorization": f"Bearer {make_service_token(scope, actor=actor)}"}


def payload(name="Meeting", *, past=False):
    offset = dtm.timedelta(days=-2 if past else 2)
    slot = (dtm.datetime.now(dtm.UTC) + offset).replace(microsecond=0)
    return {"name": name, "slots": [slot.isoformat(), (slot + dtm.timedelta(hours=1)).isoformat()]}


def create(client, headers, name="Meeting", *, past=False):
    response = client.post(f"{PREFIX}/meetings/", headers=headers, json=payload(name, past=past))
    assert response.status_code == 201
    return response.json()


@pytest.mark.parametrize("method,path", sorted(AI_OPERATIONS))
@pytest.mark.parametrize("scope", ["users", "when2meet", "when2meet/s2s", "when2meet/bot", "room-booking/s2s"])
def test_five_operations_reject_unregistered_s2s_bot_wrong_receiver_and_legacy_scopes(
    when2meet_client, make_service_token, method, path, scope
):
    path = path.replace("{meeting_ref}", "not-a-real-meeting")
    response = when2meet_client.request(method, PREFIX + path, headers=credentials(make_service_token, scope), json={})
    assert response.status_code == (403 if scope.startswith("when2meet/") and ":" not in scope else 401)


@pytest.mark.parametrize(
    "scope,actor,status",
    [
        ("when2meet/ai-tools", None, 403),
        ("when2meet/ai-tools:me", None, 401),
    ],
)
def test_signed_actor_selection_is_exact(when2meet_client, make_service_token, scope, actor, status):
    assert (
        when2meet_client.get(f"{PREFIX}/meetings/", headers=credentials(make_service_token, scope, actor)).status_code
        == status
    )


def test_rejects_invalid_credentials_and_ignores_actor_headers(when2meet_client, make_service_token, user_headers):
    path = f"{PREFIX}/meetings/"
    expired = {
        "Authorization": f"Bearer {make_service_token('when2meet/ai-tools', expires_in_seconds=-1)}",
        ACCOUNTS_ID_HEADER: ACTOR,
    }
    assert when2meet_client.get(path, headers=expired).status_code == 401
    assert when2meet_client.get(path, headers={**user_headers, ACCOUNTS_ID_HEADER: OTHER}).status_code == 200
    assert (
        when2meet_client.get(
            path, headers={**credentials(make_service_token, actor=None), "X-Telegram-User-Id": "1001"}
        ).status_code
        == 403
    )
    assert when2meet_client.get(path, headers=credentials(make_service_token, actor="wrong-id")).status_code == 401


def test_ai_creation_and_own_lists_never_take_actor_from_body_or_query(
    when2meet_client, make_service_token, auth_header_factory
):
    own = create(when2meet_client, credentials(make_service_token), "Own")
    other = create(when2meet_client, auth_header_factory(OTHER, "guard-other@innopolis.university"), "Other")
    assert own["owner_id"] == ACTOR
    listed = when2meet_client.get(
        f"{PREFIX}/meetings/", headers=credentials(make_service_token), params={"user_id": OTHER}
    )
    assert listed.status_code == 200
    assert [meeting["id"] for meeting in listed.json()] == [own["id"]]
    spoofed = when2meet_client.post(
        f"{PREFIX}/meetings/", headers=credentials(make_service_token), json={**payload(), "owner_id": OTHER}
    )
    assert spoofed.status_code == 422
    assert other["id"] != own["id"]


def test_ai_shared_reference_projection_and_own_availability_preserve_other_participants(
    when2meet_client, user_headers, make_service_token, auth_header_factory
):
    owner = auth_header_factory(OTHER, "guard-other@innopolis.university")
    meeting = create(when2meet_client, owner)
    ref = meeting["slug"]
    availability = [meeting["slots"][0]]
    other_update = when2meet_client.put(
        f"{PREFIX}/meetings/{ref}/participants", headers=owner, json={"availability": availability}
    )
    assert other_update.status_code == 200
    hidden_slot = (dtm.datetime.fromisoformat(meeting["slots"][0]) - dtm.timedelta(hours=1)).isoformat()
    assert (
        when2meet_client.put(
            f"{PREFIX}/meetings/{ref}/participants", headers=user_headers, json={"availability": [hidden_slot]}
        ).status_code
        == 200
    )
    ai = credentials(make_service_token)
    response = when2meet_client.put(
        f"{PREFIX}/meetings/{ref}/participants", headers=ai, json={"availability": availability}
    )
    assert response.status_code == 200
    result = response.json()
    assert result["owner_id"] is None
    assert len(result["participants"]) == 1
    assert result["participants"][0]["user_id"] == ACTOR
    assert result["participants"][0]["email"] == "guard-author@innopolis.university"
    assert {dtm.datetime.fromisoformat(value) for value in result["participants"][0]["availability"]} == {
        dtm.datetime.fromisoformat(value) for value in (hidden_slot, *availability)
    }
    assert "guard-other@innopolis.university" not in response.text
    assert OTHER not in response.text
    with respx.mock(assert_all_called=False) as mock:
        bulk = mock.post(f"{when2meet_client.app.state.inh_accounts.api_url.rstrip('/')}/users/by-id/get-bulk").respond(
            500
        )
        exact = when2meet_client.get(f"{PREFIX}/meetings/{meeting['id']}", headers=ai)
        assert exact.status_code == 200
        assert exact.json() == when2meet_client.get(f"{PREFIX}/meetings/{ref}", headers=ai).json()
        assert bulk.call_count == 0  # AI projection never even looks up foreign participant profiles.
    participating = when2meet_client.get(f"{PREFIX}/meetings/participating", headers=ai)
    assert [item["id"] for item in participating.json()] == [meeting["id"]]
    user_view = when2meet_client.get(f"{PREFIX}/meetings/{ref}", headers=owner).json()
    assert len(user_view["participants"]) == 2
    foreign = next(p for p in user_view["participants"] if p["user_id"] == OTHER)
    assert foreign["availability"] == availability
    spoofed = when2meet_client.put(
        f"{PREFIX}/meetings/{ref}/participants", headers=ai, json={"availability": [], "user_id": OTHER}
    )
    assert spoofed.status_code == 422


@pytest.mark.parametrize("manual", [False, True])
def test_archived_ai_reads_and_own_archive_lists_preserve_write_barrier(
    when2meet_client, make_service_token, user_headers, manual
):
    ai = credentials(make_service_token)
    meeting = create(when2meet_client, ai, past=not manual)
    if manual:
        assert (
            when2meet_client.post(f"{PREFIX}/meetings/{meeting['slug']}/archive", headers=user_headers).status_code
            == 200
        )
    read = when2meet_client.get(f"{PREFIX}/meetings/{meeting['slug']}", headers=ai)
    assert read.status_code == 200
    assert read.json()["is_archived"] is True
    assert when2meet_client.get(f"{PREFIX}/meetings/", headers=ai).json() == []
    archived = when2meet_client.get(f"{PREFIX}/meetings/", headers=ai, params={"status": "archived"})
    assert [item["id"] for item in archived.json()] == [meeting["id"]]
    assert (
        when2meet_client.put(
            f"{PREFIX}/meetings/{meeting['slug']}/participants", headers=ai, json={"availability": []}
        ).status_code
        == 409
    )


@pytest.mark.parametrize(
    "method,path",
    [
        ("patch", "/meetings/{ref}"),
        ("delete", "/meetings/{ref}"),
        ("post", "/meetings/{ref}/archive"),
        ("delete", "/meetings/{ref}/participants/someone"),
        ("post", "/meetings/{ref}/book-room"),
        ("patch", "/meetings/{ref}/book-room"),
        ("delete", "/meetings/{ref}/book-room"),
        ("get", "/meetings/{ref}/available-rooms"),
    ],
)
def test_ai_owner_has_no_adjacent_mutation_or_room_booking_authority(
    when2meet_client, make_service_token, method, path
):
    auth = credentials(make_service_token)
    meeting = create(when2meet_client, auth)
    assert (
        when2meet_client.request(method, PREFIX + path.format(ref=meeting["slug"]), headers=auth, json={}).status_code
        == 403
    )


def test_ai_hides_manageable_outlook_ids_even_for_meeting_owner(when2meet_client, make_service_token, user_headers):
    meeting = create(when2meet_client, user_headers)

    async def set_room():
        event = await Event.get(meeting["id"])
        assert event is not None
        from src.when2meet.modules.events.schemas import BookedRoom

        event.booked_room = BookedRoom(
            room_id="3.1", outlook_booking_id="private-ews-id", outlook_entry_id="private-entry"
        )
        await event.save()

    when2meet_client.portal.call(set_room)
    ai = when2meet_client.get(f"{PREFIX}/meetings/{meeting['slug']}", headers=credentials(make_service_token))
    assert ai.status_code == 200
    assert ai.json()["owner_id"] == ACTOR
    assert ai.json()["booked_room"] == {"room_id": "3.1", "outlook_booking_id": None, "outlook_entry_id": None}
    assert "private-ews-id" not in ai.text
    normal = when2meet_client.get(f"{PREFIX}/meetings/{meeting['slug']}", headers=user_headers)
    assert normal.json()["booked_room"]["outlook_booking_id"] == "private-ews-id"


def test_exact_metadata_and_generated_client_flow(when2meet_client, make_service_token):
    from src.clients.when2meet import EventCreate, ParticipantUpdate, When2MeetClient

    schema = when2meet_client.app.openapi()
    marked = {
        (method, path)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and service_scopes(operation) == ["when2meet/ai-tools"]
    }
    assert marked == AI_OPERATIONS
    selected = select_service_operations("when2meet", when2meet_client.app)
    assert not any(path.startswith("/s2s/") for path in selected["paths"])

    async def roundtrip():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=when2meet_client.app)) as http:
            api = When2MeetClient(
                http,
                "http://receiver",
                headers={"Authorization": "Bearer " + make_service_token("when2meet/ai-tools", actor=ACTOR)},
            )
            created = await api.meetings_create_meeting(EventCreate.model_validate(payload("Generated")))
            assert created.owner_id == ACTOR
            updated = await api.meetings_update_participant(
                created.slug, ParticipantUpdate(availability=[created.slots[0]])
            )
            assert updated.participants[0].user_id == ACTOR
            assert (await api.meetings_get_meeting(created.slug)).id == created.id
            assert [item.id for item in await api.meetings_get_my_meetings()] == [created.id]
            assert await api.meetings_get_participating_meetings() == []
            assert not hasattr(api, "meetings_book_room_for_meeting")
            assert not hasattr(api, "meetings_update_meeting")

    when2meet_client.portal.call(roundtrip)
