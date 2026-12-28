"""Check personal calendar access and schedule imports."""

import pytest
import respx

from src.schedule.config import settings
from tests.schedule.constants import SAMPLE_EVENT_GROUP
from tests.schedule.test_parser_compatibility import CALENDAR

ACTOR_ID = "507f1f77bcf86cd799439011"
OTHER_ID = "507f1f77bcf86cd799439012"
EMAIL = "guard-author@innopolis.university"
AI = "schedule/ai-tools"


@pytest.fixture
def actor_headers(auth_header_factory):
    return auth_header_factory(ACTOR_ID, EMAIL)


@pytest.fixture
def ai_headers(make_service_token):
    return {"Authorization": f"Bearer {make_service_token(AI, actor=ACTOR_ID)}"}


@pytest.fixture
def selected_calendars(schedule_client, parser_headers, actor_headers, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "predefined_dir", tmp_path)
    groups = {}
    for alias in ("favorite", "predefined", "hidden", "outside"):
        response = schedule_client.post(
            "/event-groups/",
            json={**SAMPLE_EVENT_GROUP, "alias": alias, "path": f"{alias}.ics"},
            headers=parser_headers,
        )
        assert response.status_code == 201
        groups[alias] = response.json()
        upload = schedule_client.put(
            f"/event-groups/{groups[alias]['id']}/schedule.ics",
            files={
                "ics_file": ("schedule.ics", CALENDAR.replace(b"Parser compatibility", alias.encode()), "text/calendar")
            },
            headers=parser_headers,
        )
        assert upload.status_code == 201
    assert (
        schedule_client.post(
            "/update-predefined-data",
            json={"users": [{"email": EMAIL, "groups": ["predefined", "hidden"]}], "academic_groups": []},
            headers=parser_headers,
        ).status_code
        == 200
    )
    me = schedule_client.get("/users/me", headers=actor_headers).json()
    assert (
        schedule_client.post(
            "/users/me/favorites", params={"group_alias": "favorite"}, headers=actor_headers
        ).status_code
        == 200
    )
    assert (
        schedule_client.post(
            "/users/me/favorites/hide", params={"group_alias": "hidden"}, headers=actor_headers
        ).status_code
        == 200
    )
    return me["id"]


def test_ai_reads_the_same_profile_and_predefined_groups_as_the_user(
    schedule_client, selected_calendars, ai_headers, actor_headers
):
    assert (
        schedule_client.post(
            "/users/me/set-moodle",
            params={"moodle_userid": 42, "moodle_calendar_authtoken": "test-moodle-key"},
            headers=actor_headers,
        ).status_code
        == 200
    )
    assert (
        schedule_client.post(
            "/users/me/linked",
            json={"alias": "private", "name": "Private test calendar", "url": "https://calendar.test/?key=test-only"},
            headers=actor_headers,
        ).status_code
        == 200
    )
    me = schedule_client.get("/users/me", headers=ai_headers)
    assert me.status_code == 200
    assert me.json()["id"] == selected_calendars
    assert me.json()["email"] == EMAIL
    assert me.json()["innohassle_id"] == ACTOR_ID
    assert me.json()["favorite_event_groups"] == ["favorite"]
    assert me.json() == schedule_client.get("/users/me", headers=actor_headers).json()
    assert "moodle_calendar_authtoken" not in me.json()
    assert "test-moodle-key" not in me.text
    assert me.json()["has_moodle_token"] is True
    assert me.json()["linked_calendars"]["private"]["url"] == "https://calendar.test/?key=test-only"
    for headers in (ai_headers, actor_headers):
        assert schedule_client.get("/users/me/predefined", headers=headers).json() == {
            "event_groups": ["predefined", "hidden"]
        }


def test_ai_personal_calendar_uses_the_same_visible_groups(
    schedule_client, selected_calendars, ai_headers, actor_headers
):
    for headers in (ai_headers, actor_headers):
        response = schedule_client.get("/users/me/all.ics", headers=headers)
        assert response.status_code == 200
        assert b"SUMMARY:favorite" in response.content
        assert b"SUMMARY:predefined" in response.content
        assert b"SUMMARY:hidden" not in response.content
        assert b"SUMMARY:outside" not in response.content
    params = {"user_id": selected_calendars, "export_type": "group"}
    assert schedule_client.get("/outside.ics", params=params).status_code == 200


def test_calendar_access_key_is_independent_of_bearer(schedule_client, user_headers):
    user_id = schedule_client.get("/users/me", headers=user_headers).json()["id"]
    path = f"/users/{user_id}/all.ics"
    key = schedule_client.post(
        "/users/me/get-schedule-access-key", params={"resource_path": path}, headers=user_headers
    ).json()["access_key"]["access_key"]
    headers = {"Authorization": "Bearer invalid"}
    assert schedule_client.get(path, params={"access_key": key}, headers=headers).status_code == 200
    assert schedule_client.get(path, params={"access_key": "wrong"}, headers=headers).status_code == 403


def test_ai_sport_keeps_external_accounts_and_sport_token_contract(schedule_client, ai_headers):
    # Resolve/cache the real Accounts actor outside the integration-specific mock boundary.
    assert schedule_client.get("/users/me", headers=ai_headers).status_code == 200
    sport_url = "https://sport.test/api/v3"
    with respx.mock(assert_all_called=True) as mock:
        exchange = mock.get(
            f"{schedule_client.app.state.inh_accounts.api_url}/tokens/generate-sport-token",
            params={"innohassle_id": ACTOR_ID},
        ).respond(200, json={"access_token": "fixture-sport-token"})
        sport = mock.get(f"{sport_url}/users/me/schedule").respond(200, json=[])
        response = schedule_client.get("/users/me/sport.ics", headers=ai_headers)
    assert response.status_code == 200
    assert b"BEGIN:VCALENDAR" in response.content
    assert exchange.calls[0].request.headers["authorization"] != ai_headers["Authorization"]
    assert sport.calls[0].request.headers["authorization"] == "Bearer fixture-sport-token"
    assert "X-Innohassle-User-Id" not in sport.calls[0].request.headers


def test_parser_ingestion_keeps_checks_transactions_and_serialization(
    schedule_client, parser_headers, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "predefined_dir", tmp_path)
    headers = parser_headers
    group = {**SAMPLE_EVENT_GROUP, "path": "parser.ics"}
    created = schedule_client.post("/event-groups/", json=group, headers=headers)
    assert created.status_code == 201
    group_id = created.json()["id"]
    assert schedule_client.post("/event-groups/", json=group, headers=headers).status_code == 409
    assert (
        schedule_client.put(f"/event-groups/{group_id}", json={"alias": "rename"}, headers=headers).status_code == 409
    )
    assert (
        schedule_client.put(f"/event-groups/{group_id}", json={"name": "Updated"}, headers=headers).status_code == 200
    )
    assert schedule_client.get("/event-groups/", headers=headers).json()["event_groups"][0]["name"] == "Updated"
    path = f"/event-groups/{group_id}/schedule.ics"
    assert (
        schedule_client.put(
            path, files={"ics_file": ("schedule.ics", CALENDAR, "text/calendar")}, headers=headers
        ).status_code
        == 201
    )
    assert (
        schedule_client.put(
            path, files={"ics_file": ("schedule.ics", CALENDAR, "text/calendar")}, headers=headers
        ).status_code
        == 200
    )
    assert (
        schedule_client.put(
            path, files={"ics_file": ("schedule.ics", b"bad", "text/plain")}, headers=headers
        ).status_code
        == 400
    )
    predefined = {"users": [], "academic_groups": []}
    assert schedule_client.post("/update-predefined-data", json=predefined, headers=headers).status_code == 200
    assert schedule_client.get("/get-predefined-data", headers=headers).json() == predefined
    assert (
        schedule_client.delete("/event-groups/by-alias", params={"alias": group["alias"]}, headers=headers).status_code
        == 200
    )
    assert schedule_client.get("/event-groups/", headers=headers).json() == {"event_groups": []}


def test_ai_predefined_uses_fresh_accounts_email_without_reassigning_local_identity(
    schedule_client, actor_headers, make_internal_token, parser_headers
):
    original_id = schedule_client.get("/users/me", headers=actor_headers).json()["id"]
    new_email = "updated-actor@innopolis.university"
    ai_headers = {
        "Authorization": "Bearer " + make_internal_token("schedule", scope=AI, act_sub=ACTOR_ID, email=new_email)
    }
    assert (
        schedule_client.post(
            "/update-predefined-data",
            json={
                "users": [
                    {"email": EMAIL, "groups": ["old-private-group"]},
                    {"email": new_email, "groups": ["current-group"]},
                ],
                "academic_groups": [],
            },
            headers=parser_headers,
        ).status_code
        == 200
    )
    me = schedule_client.get("/users/me", headers=ai_headers).json()
    assert me["id"] == original_id
    assert me["email"] == new_email
    assert schedule_client.get("/users/me/predefined", headers=ai_headers).json() == {"event_groups": ["current-group"]}


def test_matching_email_cannot_rebind_another_accounts_profile(schedule_client, actor_headers, make_internal_token):
    original = schedule_client.get("/users/me", headers=actor_headers).json()
    other = make_internal_token("schedule", scope=AI, act_sub=OTHER_ID, email=EMAIL)
    assert schedule_client.get("/users/me", headers={"Authorization": "Bearer " + other}).status_code == 409
    assert schedule_client.get("/users/me", headers=actor_headers).json() == original


def test_parser_tag_operations_keep_their_original_actorless_contract(schedule_client, parser_headers):
    tags = [{"alias": "parser-tag", "type": "parser-test", "name": "Parser tag"}]
    response = schedule_client.post("/tags/batch-create-or-read", json={"tags": tags}, headers=parser_headers)
    assert response.status_code == 200
    assert response.json()["tags"][0]["alias"] == "parser-tag"
    assert (
        schedule_client.delete("/tags/by-alias", params={"tag_alias": "parser-tag"}, headers=parser_headers).status_code
        == 200
    )
    assert (
        schedule_client.delete("/tags/by-type", params={"tag_type": "parser-test"}, headers=parser_headers).status_code
        == 200
    )
