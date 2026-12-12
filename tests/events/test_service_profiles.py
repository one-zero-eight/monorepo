"""Signed HTTP receiving profiles, real event state/roles and privacy contracts."""

from copy import deepcopy
from urllib.parse import quote

import httpx
import icalendar
import pytest
from pydantic import SecretStr

from scripts.service_openapi import select_service_operations
from src.accounts_runtime import get_accounts
from src.auth.scopes import ACCOUNTS_ID_HEADER
from src.events.config import settings
from tests.auth_contract import service_scopes
from tests.events.conftest import CLUB_ID, CLUB_ID_2, club_payload
from tests.events.helpers import create_and_publish, create_draft, description_json, draft_payload

ACTOR = "507f1f77bcf86cd799439011"
OTHER = "507f1f77bcf86cd799439012"
EMAIL = "guard-author@innopolis.university"
OTHER_EMAIL = "guard-other@innopolis.university"
AI_OPERATIONS = {
    ("GET", "/events/"),
    ("GET", "/events/{id}"),
    ("POST", "/events/{id}/enroll"),
    ("POST", "/events/{id}/unenroll"),
    ("GET", "/users/me"),
    ("GET", "/users/me/events.ics"),
    ("POST", "/drafts/"),
    ("GET", "/drafts/{id}"),
    ("PATCH", "/drafts/{id}"),
    ("PUT", "/drafts/{id}/locales/{locale}"),
    ("POST", "/drafts/{id}/hosts/clubs"),
}


def credentials(make_service_token, scope="events/ai-tools", actor=ACTOR):
    return {"Authorization": f"Bearer {make_service_token(scope, actor=actor)}"}


@pytest.fixture
def actor_roles(monkeypatch, clubs_owned_by, clubs_by_id):
    monkeypatch.setattr(settings, "event_manager_emails", [*settings.event_manager_emails, EMAIL])
    monkeypatch.setattr(settings, "moderator_emails", [*settings.moderator_emails, EMAIL])
    monkeypatch.setitem(clubs_owned_by, ACTOR, [{"club_id": CLUB_ID, "title": "Own club"}])
    monkeypatch.setitem(clubs_owned_by, OTHER, [{"club_id": CLUB_ID_2, "title": "Other club"}])
    monkeypatch.setitem(clubs_by_id, CLUB_ID, club_payload())
    monkeypatch.setitem(clubs_by_id, CLUB_ID_2, club_payload(CLUB_ID_2, "other", "Other club"))


@pytest.fixture
def published(events_client, user_headers, superadmin_headers):
    return create_and_publish(events_client, user_headers, superadmin_headers)["id"]


@pytest.mark.parametrize("method,path", sorted(AI_OPERATIONS))
@pytest.mark.parametrize("scope", ["users", "events/s2s", "events/bot", "clubs/ai-tools"])
def test_all_eleven_ai_operations_reject_legacy_s2s_bot_and_wrong_receiver(
    events_client, make_service_token, method, path, scope
):
    path = path.replace("{id}", "64b7de000000000000000001").replace("{locale}", "en")
    response = events_client.request(method, path, headers=credentials(make_service_token, scope), json={})
    assert response.status_code == (403 if scope.startswith("events/") and ":" not in scope else 401)


@pytest.mark.parametrize(
    "scope,actor,status",
    [
        ("events/ai-tools", None, 403),
        ("events/ai-tools:me", None, 401),
    ],
)
def test_exact_signed_ai_actor_selection(events_client, make_service_token, scope, actor, status):
    assert events_client.get("/events/", headers=credentials(make_service_token, scope, actor)).status_code == status


def test_ai_credential_header_and_canonical_actor_errors(events_client, make_service_token, make_user_token):
    assert (
        events_client.get("/events/", headers=credentials(make_service_token, actor="NOT-CANONICAL")).status_code == 401
    )
    expired = {
        "Authorization": f"Bearer {make_service_token('events/ai-tools', expires_in_seconds=-1)}",
        ACCOUNTS_ID_HEADER: ACTOR,
    }
    assert events_client.get("/events/", headers=expired).status_code == 401
    user = {"Authorization": f"Bearer {make_user_token(ACTOR, EMAIL)}", ACCOUNTS_ID_HEADER: OTHER}
    assert events_client.get("/events/", headers=user).status_code == 200
    telegram = {**credentials(make_service_token, actor=None), "X-Telegram-User-Id": "1001"}
    assert events_client.get("/events/", headers=telegram).status_code == 403
    both = {**credentials(make_service_token), "X-Telegram-User-Id": "1001"}
    assert events_client.get("/events/", headers=both).status_code == 200


def test_ai_moderator_enrollment_is_own_and_never_discloses_other_emails_or_moderation(
    events_client, published, actor_roles, make_service_token, auth_header_factory
):
    other = auth_header_factory(OTHER, OTHER_EMAIL)
    assert events_client.post(f"/events/{published}/enroll", headers=other).status_code == 200
    ai = credentials(make_service_token)
    before = events_client.get(f"/events/{published}", headers=ai)
    assert before.status_code == 200
    assert before.json()["enrolled"] is False
    assert before.json()["enrolled_count"] == 1
    enrolled = events_client.post(f"/events/{published}/enroll", headers=ai)
    assert enrolled.status_code == 200
    assert enrolled.json()["enrolled"] is True
    assert enrolled.json()["enrolled_count"] == 2
    for payload in (before.json(), enrolled.json()):
        assert payload["enrolled_emails"] is None
        assert payload["approved_by"] is None
        assert payload["approved_at"] is None
        assert payload["revision"] is None
        assert OTHER_EMAIL not in str(payload)
    listed = events_client.get("/events/", headers=ai).json()
    assert listed[0]["enrolled"] is True
    assert listed[0]["enrolled_count"] == 2
    assert listed[0]["approved_by"] is None
    ordinary = events_client.get(f"/events/{published}", headers=auth_header_factory(ACTOR, EMAIL)).json()
    assert set(ordinary["enrolled_emails"]) == {EMAIL, OTHER_EMAIL}
    assert ordinary["approved_by"] is not None
    unenrolled = events_client.post(f"/events/{published}/unenroll", headers=ai).json()
    assert unenrolled["enrolled"] is False
    assert unenrolled["enrolled_count"] == 1
    assert events_client.get(f"/events/{published}", headers=other).json()["enrolled"] is True


def test_ai_uses_fresh_accounts_email_for_enrollment_and_personal_feed(
    events_client, published, make_service_token, auth_header_factory, inh_accounts_mock_users, monkeypatch
):
    fresh_email = "fresh-calendar@innopolis.university"
    account = deepcopy(inh_accounts_mock_users[ACTOR])
    account["innopolis_info"]["email"] = fresh_email
    monkeypatch.setitem(inh_accounts_mock_users, ACTOR, account)
    # The SDK intentionally caches Accounts lookups for five minutes. Its public
    # lifecycle reset isolates the changed fixture, without changing production TTL.
    events_client.portal.call(get_accounts("events").aclose)
    try:
        ai = credentials(make_service_token)
        assert events_client.post(f"/events/{published}/enroll", headers=ai).status_code == 200
        fresh = events_client.get(f"/events/{published}", headers=auth_header_factory(ACTOR, fresh_email))
        assert fresh.json()["enrolled"] is True
        old = events_client.get(f"/events/{published}", headers=auth_header_factory(ACTOR, EMAIL))
        assert old.json()["enrolled"] is False
        assert published in events_client.get("/users/me/events.ics", headers=ai).text
    finally:
        events_client.portal.call(get_accounts("events").aclose)


def test_ai_capacity_uses_current_actor_and_preserves_no_other_enrollment(
    events_client, user_headers, superadmin_headers, make_service_token
):
    published = create_and_publish(
        events_client, user_headers, superadmin_headers, enrollment={"type": "internal", "capacity": 1}
    )["id"]
    assert events_client.post(f"/events/{published}/enroll", headers=credentials(make_service_token)).status_code == 200
    denied = events_client.post(f"/events/{published}/enroll", headers=credentials(make_service_token, actor=OTHER))
    assert denied.status_code == 400
    assert (
        events_client.get(f"/events/{published}", headers=credentials(make_service_token, actor=OTHER)).json()[
            "enrolled"
        ]
        is False
    )


def test_ai_draft_workflow_preserves_roles_owned_hosts_and_can_edit_even_for_moderators(
    events_client, actor_roles, make_service_token, user_headers
):
    ai = credentials(make_service_token)
    created = events_client.post("/drafts/", headers=ai, json=draft_payload())
    assert created.status_code == 200
    draft = created.json()
    assert draft["creator_id"] == ACTOR
    assert draft["can_edit"] is True
    assert draft["can_submit"] is False
    id = draft["id"]
    patched = events_client.patch(f"/drafts/{id}", headers=ai, json={"location": "Main Hall"})
    assert patched.status_code == 200
    assert patched.json()["data"]["location"]["display_name"] == "Main Hall"
    localized = events_client.put(
        f"/drafts/{id}/locales/en", headers=ai, json={"name": "Own draft", "description": description_json("Own text")}
    )
    assert localized.status_code == 200
    assert events_client.post(f"/drafts/{id}/hosts/clubs", headers=ai, json={"club_id": CLUB_ID_2}).status_code == 400
    hosted = events_client.post(f"/drafts/{id}/hosts/clubs", headers=ai, json={"club_id": CLUB_ID})
    assert hosted.status_code == 200
    assert hosted.json()["can_submit"] is False
    assert events_client.get(f"/drafts/{id}", headers=ai).status_code == 200
    assert events_client.get(f"/drafts/{id}", headers=credentials(make_service_token, actor=OTHER)).status_code == 404
    foreign = create_draft(events_client, user_headers)["id"]
    assert events_client.get(f"/drafts/{foreign}", headers=ai).status_code == 404
    assert events_client.patch(f"/drafts/{foreign}", headers=ai, json={"location": "Changed"}).status_code == 404
    assert (
        events_client.put(f"/drafts/{id}/locales/de", headers=ai, json={"name": "X", "description": None}).status_code
        == 400
    )


def test_plain_ai_actor_cannot_create_drafts_without_actual_role(events_client, make_service_token):
    assert (
        events_client.post("/drafts/", headers=credentials(make_service_token), json=draft_payload()).status_code == 403
    )


def test_ai_invited_cohost_can_view_but_not_edit_until_host_is_present(
    events_client, actor_roles, make_service_token, user_headers, auth_header_factory
):
    draft = create_draft(events_client, user_headers)["id"]
    assert (
        events_client.post(
            f"/drafts/{draft}/hosts/invitations", headers=user_headers, json={"club_id": CLUB_ID}
        ).status_code
        == 200
    )
    ai = credentials(make_service_token)
    viewed = events_client.get(f"/drafts/{draft}", headers=ai)
    assert viewed.status_code == 200
    assert viewed.json()["can_edit"] is False
    assert events_client.patch(f"/drafts/{draft}", headers=ai, json={"location": "Changed"}).status_code == 404

    user_actor = auth_header_factory(ACTOR, EMAIL)
    assert events_client.post(f"/drafts/{draft}/accept", headers=user_actor).status_code == 200
    assert events_client.patch(f"/drafts/{draft}", headers=ai, json={"location": "Changed"}).status_code == 200


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/drafts/"),
        ("DELETE", "/drafts/{id}"),
        ("DELETE", "/events/{id}"),
        ("POST", "/submissions/{id}"),
        ("GET", "/submissions/"),
        ("GET", "/submissions/{id}"),
        ("POST", "/submissions/{id}/approve"),
        ("POST", "/submissions/{id}/decline"),
        ("POST", "/drafts/{id}/hosts/external"),
        ("POST", "/drafts/{id}/hosts/invitations"),
        ("POST", "/drafts/{id}/accept"),
        ("POST", "/drafts/{id}/image"),
        ("GET", "/drafts/{id}/image"),
        ("POST", "/drafts/{id}/restore"),
        ("POST", "/drafts/{id}/links"),
        ("GET", "/events/{id}/image"),
        ("GET", "/submissions/{id}/image"),
        ("GET", "/locales"),
        ("GET", "/events.ics"),
    ],
)
def test_ai_moderator_has_no_extra_publish_private_asset_or_mutation_authority(
    events_client, actor_roles, make_service_token, method, path
):
    response = events_client.request(
        method, path.format(id="64b7de000000000000000001"), headers=credentials(make_service_token), json={}
    )
    assert response.status_code == 403


@pytest.mark.parametrize("path", ["/s2s/events.ics", f"/s2s/users/{EMAIL}/events.ics"])
@pytest.mark.parametrize("scope", ["users", "events/ai-tools", "clubs/s2s", "events/s2s:me", f"events/s2s:{ACTOR}"])
def test_s2s_calendars_reject_other_profiles_and_bound_grants(events_client, make_service_token, path, scope):
    assert events_client.get(path, headers=credentials(make_service_token, scope, None)).status_code == (
        403 if scope.startswith("events/") and ":" not in scope else 401
    )


@pytest.mark.parametrize("path", ["/s2s/events.ics", f"/s2s/users/{EMAIL}/events.ics"])
def test_s2s_rejects_user_bound_and_static_credentials(events_client, user_headers, make_service_token, path):
    assert events_client.get(path, headers=user_headers).status_code == 403
    assert events_client.get(path, headers=credentials(make_service_token, "events/s2s")).status_code == 403
    assert events_client.get(path, headers={"Authorization": "Bearer test-events-api-key"}).status_code == 401


def test_s2s_and_ai_feeds_share_published_only_projection_and_explicit_target(
    events_client, published, user_headers, make_service_token, caplog
):
    ai = credentials(make_service_token)
    assert events_client.post(f"/events/{published}/enroll", headers=ai).status_code == 200
    draft = create_draft(events_client, user_headers)
    token = make_service_token("events/s2s", sub="arbitrary-machine")
    auth = {"Authorization": f"Bearer {token}"}
    own = events_client.get("/users/me/events.ics", headers=ai)
    machine = events_client.get(f"/s2s/users/{quote(EMAIL, safe='')}/events.ics", headers=auth)
    assert own.status_code == machine.status_code == 200
    assert own.content == machine.content
    calendar = icalendar.Calendar.from_ical(machine.content)
    assert [str(event["uid"]) for event in calendar.walk("VEVENT")] == [f"event-{published}@innohassle.ru"]
    assert draft["id"] not in machine.text
    all_events = events_client.get("/s2s/events.ics", headers=auth)
    assert all_events.content == events_client.get("/events.ics").content
    assert events_client.get(f"/s2s/users/{OTHER_EMAIL}/events.ics", headers=auth).status_code == 200
    assert events_client.get(f"/users/integrations/schedule/{EMAIL}/events.ics", headers=auth).status_code == 404
    assert '"sub": "arbitrary-machine"' in caplog.text
    assert f'"email": "{EMAIL}"' in caplog.text
    assert token not in caplog.text


def test_runtime_metadata_and_client_selection_are_exact(events_client):
    schema = events_client.app.openapi()
    marked = {
        (method.upper(), path): service_scopes(operation)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and service_scopes(operation)
    }
    assert {key for key, profiles in marked.items() if profiles == ["events/ai-tools"]} == AI_OPERATIONS
    assert {key for key, profiles in marked.items() if profiles == ["events/s2s"]} == {
        ("GET", "/s2s/events.ics"),
        ("GET", "/s2s/users/{email}/events.ics"),
    }
    selected = select_service_operations("events", schema)
    assert (
        sum(method in {"get", "post", "patch", "put"} for item in selected["paths"].values() for method in item) == 13
    )


def test_generated_ai_client_performs_real_draft_and_enrollment_flow(
    events_client, published, actor_roles, make_service_token
):
    from src.clients.events import CreateDraft, EventsClient, PatchDraft

    async def roundtrip():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=events_client.app)) as http:
            client = EventsClient(
                http,
                "http://receiver",
                headers={"Authorization": "Bearer " + make_service_token("events/ai-tools", actor=ACTOR)},
            )
            enrolled = await client.events_enroll(published)
            assert enrolled.enrolled is True
            assert enrolled.enrolled_emails is None
            draft = await client.drafts_create_draft(CreateDraft(location="108"))
            assert draft.creator_id == ACTOR
            assert draft.can_submit is False
            result = await client.drafts_patch_draft(draft.id, PatchDraft(location="Main Hall"))
            assert result.data.location is not None
            assert result.data.location.display_name == "Main Hall"
            await client.events_unenroll(published)
            assert not hasattr(client, "submissions_approve_submission")

    events_client.portal.call(roundtrip)


def test_schedule_adapter_reaches_signed_feed_receiver_with_process_credential(
    events_client, published, make_internal_token, monkeypatch
):
    from src.schedule.config import settings as schedule_settings
    from src.schedule.config_schema import EventsSettings
    from src.schedule.modules.ics.utils import InternalIntegrationClients

    token = make_internal_token("events", scope="events/s2s", act_sub="all", sub="schedule-process")
    monkeypatch.setattr(
        schedule_settings, "events", EventsSettings(api_url="http://receiver", local_token=SecretStr(token))
    )

    async def roundtrip():
        adapter = InternalIntegrationClients(transport=httpx.ASGITransport(app=events_client.app))
        try:
            content = await adapter.events().events_s2s_get_events_ics()
            assert published in content
            personal = await adapter.events().events_s2s_get_user_events_ics(EMAIL)
            assert icalendar.Calendar.from_ical(personal).walk("VEVENT") == []
        finally:
            await adapter.aclose()

    events_client.portal.call(roundtrip)
