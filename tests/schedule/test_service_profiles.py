"""Check personal calendar access and schedule imports."""

import json

import pytest
import respx

from src.logging_ import logger
from src.schedule.config import settings
from tests.schedule.constants import SAMPLE_EVENT_GROUP
from tests.schedule.test_parser_compatibility import CALENDAR

ACTOR_ID = "507f1f77bcf86cd799439011"
OTHER_ID = "507f1f77bcf86cd799439012"
EMAIL = "guard-author@innopolis.university"
AI = "schedule/ai-tools"
UNREGISTERED_S2S = "schedule/s2s"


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
    assert me.json()["moodle_calendar_authtoken"] == "test-moodle-key"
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
    assert schedule_client.get("/outside.ics", params=params, headers=ai_headers).status_code == 403


def test_ai_cannot_use_another_users_id_or_access_key(
    schedule_client, selected_calendars, ai_headers, auth_header_factory
):
    other_headers = auth_header_factory(OTHER_ID, "guard-other@innopolis.university")
    other_id = schedule_client.get("/users/me", headers=other_headers).json()["id"]
    path = f"/users/{other_id}/all.ics"
    key = schedule_client.post(
        "/users/me/get-schedule-access-key", params={"resource_path": path}, headers=other_headers
    ).json()["access_key"]["access_key"]
    assert schedule_client.get(path, params={"access_key": key}).status_code == 200
    assert schedule_client.get(path, params={"access_key": key}, headers=ai_headers).status_code == 403
    assert (
        schedule_client.get(
            "/favorite.ics", params={"user_id": other_id, "export_type": "web", "access_key": key}, headers=ai_headers
        ).status_code
        == 403
    )


@pytest.mark.parametrize("path", ["/users/me/music-room.ics", "/tags/", "/events.ics"])
def test_ai_cannot_read_other_unmarked_operations(schedule_client, ai_headers, path):
    assert schedule_client.get(path, headers=ai_headers).status_code == 403


@pytest.mark.parametrize(
    "path,params,body",
    [
        ("/users/me/favorites", {"group_alias": "favorite"}, None),
        ("/users/me/get-schedule-access-key", {"resource_path": "/users/0/all.ics"}, None),
        ("/users/me/linked", {}, {"alias": "forbidden", "url": "https://calendar.test"}),
    ],
)
def test_ai_does_not_inherit_profile_mutations(schedule_client, ai_headers, path, params, body):
    assert schedule_client.post(path, params=params, json=body, headers=ai_headers).status_code == 403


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
    assert schedule_client.get("/users/me", headers={"Authorization": "Bearer " + other}).status_code == 401
    assert schedule_client.get("/users/me", headers=actor_headers).json() == original


def test_admin_actor_does_not_remove_ai_profile_restrictions(schedule_client, make_internal_token):
    fields = {"email": EMAIL, "roles": ["innohassle_admin"]}
    user = make_internal_token("schedule", uid=ACTOR_ID, **fields)
    ai = make_internal_token("schedule", scope=AI, act_sub=ACTOR_ID, **fields)
    assert schedule_client.get("/get-predefined-data", headers={"Authorization": "Bearer " + user}).status_code == 200
    headers = {"Authorization": "Bearer " + ai}
    assert schedule_client.get("/get-predefined-data", headers=headers).status_code == 403
    assert (
        schedule_client.post(
            "/update-predefined-data", json={"users": [], "academic_groups": []}, headers=headers
        ).status_code
        == 403
    )
    assert (
        schedule_client.post("/users/me/favorites", params={"group_alias": "anything"}, headers=headers).status_code
        == 403
    )


@pytest.mark.parametrize("scope", [None, "parser", "users", AI, UNREGISTERED_S2S, "schedule/s2s:me"])
@pytest.mark.parametrize(
    "method,path,body",
    [
        ("GET", "/s2s/event-groups/", None),
        ("POST", "/s2s/event-groups/", SAMPLE_EVENT_GROUP),
        ("POST", "/s2s/event-groups/batch-create-or-read", {"event_groups": []}),
        ("PUT", "/s2s/event-groups/1", {"name": "forbidden"}),
        ("DELETE", "/s2s/event-groups/by-alias?alias=any", None),
        ("DELETE", "/s2s/event-groups/by-tag-alias?tag_alias=any", None),
        ("PUT", "/s2s/event-groups/1/schedule.ics", None),
        ("POST", "/s2s/tags/batch-create-or-read", {"tags": []}),
        ("DELETE", "/s2s/tags/by-alias?tag_alias=any", None),
        ("DELETE", "/s2s/tags/by-type?tag_type=any", None),
        ("GET", "/s2s/get-predefined-data", None),
        ("POST", "/s2s/update-predefined-data", {"users": [], "academic_groups": []}),
    ],
)
def test_no_speculative_s2s_publishing_or_admin_operation_is_exposed(
    schedule_client, make_service_token, scope, method, path, body
):
    headers = {} if scope is None else {"Authorization": f"Bearer {make_service_token(scope)}"}
    assert schedule_client.request(method, path, json=body, headers=headers).status_code == 404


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


def test_safe_ai_audit_identifies_caller_and_real_actor_without_credentials(
    schedule_client, make_service_token, caplog
):
    token = make_service_token(AI, actor=ACTOR_ID, sub="unlisted-caller")
    logger.addHandler(caplog.handler)
    try:
        response = schedule_client.get(
            "/users/me", headers={"Authorization": f"Bearer {token}", "X-Innohassle-User-Id": ACTOR_ID}
        )
    finally:
        logger.removeHandler(caplog.handler)
    assert response.status_code == 200
    records = [
        record.getMessage() for record in caplog.records if record.getMessage().startswith("Service authorization ")
    ]
    assert len(records) == 1
    assert token not in caplog.text
    assert json.loads(records[0].removeprefix("Service authorization ")) == {
        "sub": "unlisted-caller",
        "client_id": None,
        "act_sub": ACTOR_ID,
        "accepted": "ServiceJWT(schedule/ai-tools, act_sub=uid)",
        "operation": "/users/me",
    }


def test_schedule_does_not_publish_s2s_or_parser_routes(schedule_client):
    schema = schedule_client.get("/openapi.json").json()
    assert not any(path.startswith("/s2s/") for path in schema["paths"])
    assert not any(path.startswith("/parse") for path in schema["paths"])
