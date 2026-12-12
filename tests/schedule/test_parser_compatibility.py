"""The unchanged external Parsers wire contract, exercised only against the receiver."""

from uuid import uuid4

import icalendar
import pytest
from fastapi.testclient import TestClient

from src.schedule.config import settings
from tests.schedule.constants import SAMPLE_EVENT_GROUP

CALENDAR = (
    b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:parser-compat@example.test\r\n"
    b"DTSTART:20270101T100000Z\r\nDTEND:20270101T110000Z\r\nSUMMARY:Parser compatibility\r\n"
    b"END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_unchanged_parser_catalog_batch_and_multipart_upload_contract(
    schedule_client: TestClient, parser_headers, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "predefined_dir", tmp_path)
    alias = f"legacy-{uuid4().hex}"
    payload = {"event_groups": [{**SAMPLE_EVENT_GROUP, "alias": alias, "path": "legacy.ics"}]}
    catalog = schedule_client.get("/event-groups/", headers=parser_headers)
    assert catalog.status_code == 200
    assert catalog.json() == {"event_groups": []}

    batch = schedule_client.post("/event-groups/batch-create-or-read", json=payload, headers=parser_headers)
    assert batch.status_code == 201
    group = batch.json()["event_groups"][0]
    assert group["alias"] == alias
    assert isinstance(group["id"], int)
    repeated = schedule_client.post("/event-groups/batch-create-or-read", json=payload, headers=parser_headers)
    assert repeated.status_code == 201
    # The existing upsert refreshes timestamps; stable group identity is the caller contract.
    assert repeated.json()["event_groups"][0]["id"] == group["id"]
    assert repeated.json()["event_groups"][0]["alias"] == group["alias"]

    path = f"/event-groups/{group['id']}/schedule.ics"
    upload = schedule_client.put(
        path, files={"ics_file": ("ics_file", CALENDAR, "text/calendar")}, headers=parser_headers
    )
    assert upload.status_code == 201
    assert upload.json() == {"detail": "File uploaded successfully"}
    first = schedule_client.get("/event-groups/", headers=parser_headers).json()
    unchanged = schedule_client.put(
        path, files={"ics_file": ("ics_file", CALENDAR, "text/calendar")}, headers=parser_headers
    )
    assert unchanged.status_code == 200
    assert unchanged.json() == {"detail": "File already exists and content is the same"}
    assert schedule_client.get("/event-groups/", headers=parser_headers).json() == first
    assert (tmp_path / "ics" / "legacy.ics").read_bytes() == icalendar.Calendar.from_ical(CALENDAR).to_ical()


@pytest.mark.parametrize("credential", ["missing", "malformed", "expired", "wrong-scope", "prefix", "user", "new-s2s"])
def test_parser_mutations_require_a_valid_import_grant(
    schedule_client, make_service_token, make_user_token, credential, tmp_path, monkeypatch, parser_headers
):
    monkeypatch.setattr(settings, "predefined_dir", tmp_path)
    created = schedule_client.post(
        "/event-groups/", json={**SAMPLE_EVENT_GROUP, "path": "rejected.ics"}, headers=parser_headers
    ).json()
    tokens = {
        "malformed": "not-a-jwt",
        "expired": make_service_token("schedule/import-schedule", expires_in_seconds=-3600),
        "wrong-scope": make_service_token("users", sub="parser"),
        "prefix": make_service_token("parser-extra"),
        "user": make_user_token("507f1f77bcf86cd799439050", "test-user-1@innopolis.university"),
        "new-s2s": make_service_token("schedule/s2s"),
    }
    headers = {} if credential == "missing" else {"Authorization": f"Bearer {tokens[credential]}"}
    batch = schedule_client.post("/event-groups/batch-create-or-read", json={"event_groups": []}, headers=headers)
    upload = schedule_client.put(
        f"/event-groups/{created['id']}/schedule.ics",
        files={"ics_file": ("ics_file", CALENDAR, "text/calendar")},
        headers=headers,
    )
    for response in (batch, upload):
        assert response.status_code == (403 if credential in ("user", "new-s2s") else 401)
    assert not (tmp_path / "ics" / "rejected.ics").exists()


@pytest.mark.parametrize("credential", ["missing", "malformed", "expired", "wrong-scope"])
def test_catalog_accepts_anonymous_but_not_invalid_credentials(schedule_client, make_service_token, credential):
    tokens = {
        "malformed": "not-a-jwt",
        "expired": make_service_token("schedule/import-schedule", expires_in_seconds=-3600),
        "wrong-scope": make_service_token("users"),
    }
    headers = {} if credential == "missing" else {"Authorization": f"Bearer {tokens[credential]}"}
    response = schedule_client.get("/event-groups/", headers=headers)
    assert response.status_code == (200 if credential == "missing" else 401)


def test_existing_parser_maintenance_and_user_admin_predefined_are_preserved(
    schedule_client, parser_headers, superadmin_headers, user_headers
):
    tags = schedule_client.post(
        "/tags/batch-create-or-read",
        json={"tags": [{"alias": "legacy-tag", "type": "legacy", "name": "Legacy tag"}]},
        headers=parser_headers,
    )
    assert tags.status_code == 200
    group = schedule_client.post(
        "/event-groups/",
        json={**SAMPLE_EVENT_GROUP, "tags": [{"alias": "legacy-tag", "type": "legacy", "name": "Legacy tag"}]},
        headers=parser_headers,
    ).json()
    assert (
        schedule_client.put(
            f"/event-groups/{group['id']}", json={"name": "Changed"}, headers=parser_headers
        ).status_code
        == 200
    )
    predefined = {"users": [], "academic_groups": []}
    for headers in (parser_headers, superadmin_headers):
        assert schedule_client.post("/update-predefined-data", json=predefined, headers=headers).status_code == 200
        assert schedule_client.get("/get-predefined-data", headers=headers).json() == predefined
    assert schedule_client.get("/get-predefined-data", headers=user_headers).status_code == 403
    assert (
        schedule_client.delete(
            "/event-groups/by-alias", params={"alias": group["alias"]}, headers=parser_headers
        ).status_code
        == 200
    )
    assert (
        schedule_client.delete("/tags/by-type", params={"tag_type": "legacy"}, headers=parser_headers).status_code
        == 200
    )


def test_actor_headers_never_upgrade_an_ordinary_user(schedule_client, user_headers):
    headers = {**user_headers, "X-Innohassle-User-Id": "507f1f77bcf86cd799439012"}
    assert schedule_client.get("/get-predefined-data", headers=headers).status_code == 403


@pytest.mark.parametrize(
    "method,path,body,expected",
    [
        ("GET", "/s2s/event-groups/", None, 404),
        ("POST", "/s2s/event-groups/batch-create-or-read", {"event_groups": []}, 404),
        ("GET", "/s2s/get-predefined-data", None, 404),
        ("GET", "/users/me", None, 403),
        ("GET", "/users/me/predefined", None, 403),
        ("GET", "/users/me/sport.ics", None, 403),
    ],
)
def test_parser_scope_keeps_no_speculative_s2s_or_ordinary_actor_authority(
    schedule_client, parser_headers, method, path, body, expected
):
    response = schedule_client.request(method, path, json=body, headers=parser_headers)
    assert response.status_code == expected
