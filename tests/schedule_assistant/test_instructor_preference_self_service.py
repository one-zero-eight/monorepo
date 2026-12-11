import datetime as dtm

import pytest
import pytest_asyncio

from src.schedule_assistant.utcnow import utcnow
from tests.schedule_assistant.terms import TERM, TERM_ID, term_payload


@pytest_asyncio.fixture
async def preference_fixtures(
    authenticated_client,
    schedule_config_repo,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "src.schedule_assistant.dependencies.settings.moderator_emails",
        ["test@test.com"],
    )

    term = term_payload(
        "Fall",
        {"start_date": "2026-09-01", "end_date": "2026-12-31"},
        days=["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"],
        time_slots=[
            {"start_time": "09:00:00", "end_time": "10:30:00"},
            {"start_time": "10:40:00", "end_time": "12:10:00"},
        ],
    )
    await authenticated_client.put(f"{TERM}/schedule-config/term", json=term)
    await authenticated_client.post(
        f"{TERM}/schedule-config/instructors",
        json={
            "id": "pi-1",
            "email": "test@test.com",
            "name_en": "Test PI",
            "slot_preferences": [],
        },
    )
    return term


@pytest.mark.asyncio
async def test_get_and_update_my_preferences(authenticated_client, preference_fixtures):
    get_response = await authenticated_client.get(f"{TERM}/instructor-preferences/me")
    assert get_response.status_code == 200
    body = get_response.json()
    assert body["instructor_id"] == "pi-1"
    assert body["email"] == "test@test.com"

    put_response = await authenticated_client.put(
        f"{TERM}/instructor-preferences/me",
        json={
            "slot_preferences": [
                {
                    "weekday": "MONDAY",
                    "start_time": "09:00:00",
                    "level": "preferred",
                }
            ]
        },
    )
    assert put_response.status_code == 200
    assert put_response.json()["slot_preferences"] == [
        {
            "weekday": "MONDAY",
            "start_time": "09:00:00",
            "level": "preferred",
        }
    ]


@pytest.mark.asyncio
async def test_share_link_roundtrip(authenticated_client, preference_fixtures):
    share = await authenticated_client.post(f"{TERM}/instructor-preferences/pi-1/share-link")
    assert share.status_code == 200
    token = share.json()["token"]
    assert "." not in token
    assert 8 <= len(token) <= 16

    get_response = await authenticated_client.get(f"/instructor-preferences/link/{token}")
    assert get_response.status_code == 200
    assert get_response.json()["instructor_id"] == "pi-1"

    put_response = await authenticated_client.put(
        f"/instructor-preferences/link/{token}",
        json={
            "slot_preferences": [
                {
                    "weekday": "TUESDAY",
                    "start_time": "10:40:00",
                    "level": "banned",
                }
            ]
        },
    )
    assert put_response.status_code == 200
    assert put_response.json()["slot_preferences"][0]["level"] == "banned"


@pytest.mark.asyncio
async def test_share_link_reuses_unexpired_key(authenticated_client, preference_fixtures):
    first = await authenticated_client.post(f"{TERM}/instructor-preferences/pi-1/share-link")
    second = await authenticated_client.post(f"{TERM}/instructor-preferences/pi-1/share-link")
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["token"] == second.json()["token"]
    assert first.json()["expires_at"] == second.json()["expires_at"]


@pytest.mark.asyncio
async def test_unknown_and_expired_invite_key(authenticated_client, preference_fixtures, preference_invite_repo):
    from src.schedule_assistant.models import PreferenceInviteLinkRow
    from src.schedule_assistant.storage import open_session

    unknown = await authenticated_client.get("/instructor-preferences/link/does-not-exist")
    assert unknown.status_code == 404

    invite = preference_invite_repo.get_or_create_for_instructor(
        TERM_ID,
        "pi-1",
        created_by="test@test.com",
    )
    with open_session() as session:
        row = session.get(PreferenceInviteLinkRow, invite.key)
        assert row is not None
        row.expires_at = utcnow() - dtm.timedelta(hours=1)
        session.commit()

    expired = await authenticated_client.get(f"/instructor-preferences/link/{invite.key}")
    assert expired.status_code == 404


@pytest.mark.asyncio
async def test_instructor_fills_preferences_of_hidden_term(
    authenticated_client, preference_fixtures, monkeypatch: pytest.MonkeyPatch
):
    """Preferences are gathered before a term is shown to everyone; the timetable itself stays hidden."""
    await authenticated_client.patch(f"/terms/{TERM_ID}", json={"status": "hidden"})
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["other@innopolis.ru"])

    get_response = await authenticated_client.get(f"{TERM}/instructor-preferences/me")
    assert get_response.status_code == 200
    assert get_response.json()["term_id"] == TERM_ID
    put_response = await authenticated_client.put(
        f"{TERM}/instructor-preferences/me",
        json={"slot_preferences": [{"weekday": "MONDAY", "start_time": "09:00:00", "level": "banned"}]},
    )
    assert put_response.status_code == 200
    assert (await authenticated_client.get(f"{TERM}/schedule-config/courses")).status_code == 404
