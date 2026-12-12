"""Generated Schedule AI clients against the actual signed-token HTTP receiver."""

import httpx
import pytest

from src.clients.schedule import ScheduleClient
from src.clients.schedule.exceptions import ApiError
from src.schedule.config import settings
from tests.schedule.test_parser_compatibility import CALENDAR


def test_generated_ai_client_roundtrips_catalog_calendar_and_real_user_identity(
    schedule_client, schedule_portal, make_service_token, parser_headers, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "predefined_dir", tmp_path)
    created = schedule_client.post(
        "/event-groups/",
        json={"alias": "generated-group", "name": "Generated", "path": "generated.ics"},
        headers=parser_headers,
    )
    assert created.status_code == 201
    uploaded = schedule_client.put(
        f"/event-groups/{created.json()['id']}/schedule.ics",
        files={"ics_file": ("calendar.ics", CALENDAR, "text/calendar")},
        headers=parser_headers,
    )
    assert uploaded.status_code == 201

    async def roundtrip() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=schedule_client.app)) as http:
            client = ScheduleClient(
                http,
                "http://test",
                headers={
                    "Authorization": "Bearer "
                    + make_service_token("schedule/ai-tools", actor="507f1f77bcf86cd799439011")
                },
            )
            actor = "507f1f77bcf86cd799439011"
            me = await client.users_get_me(x__innohassle__user__id=actor)
            assert me.innohassle_id == actor
            catalog = await client.event_groups_list_event_groups(x__innohassle__user__id=actor)
            assert [group.id for group in catalog.event_groups] == [created.json()["id"]]
            calendar = await client.ics_get_event_group_ics_by_alias(
                "generated-group", me.id, "group", x__innohassle__user__id=actor
            )
            assert "UID:parser-compat@example.test" in calendar
            assert "SUMMARY:Parser compatibility" in calendar
            with pytest.raises(ApiError) as error:
                await client.ics_get_event_group_ics_by_alias(
                    "generated-group", 0, "group", x__innohassle__user__id=actor
                )
            assert error.value.status_code == 403

    schedule_portal.call(roundtrip)


def test_generated_ai_identity_header_cannot_override_signed_actor(
    schedule_client, schedule_portal, make_service_token
):
    async def roundtrip() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=schedule_client.app)) as http:
            client = ScheduleClient(
                http,
                "http://test",
                headers={
                    "Authorization": "Bearer "
                    + make_service_token("schedule/ai-tools", actor="507f1f77bcf86cd799439011")
                },
            )
            first = await client.users_get_me()
            second = await client.users_get_me(x__innohassle__user__id="507f1f77bcf86cd799439012")
            assert first.id == second.id
            assert first.innohassle_id == "507f1f77bcf86cd799439011"
            assert "X-Innohassle-User-Id" not in http.headers

    schedule_portal.call(roundtrip)


def test_generated_schedule_client_has_no_unconfirmed_publishing_or_admin_methods():
    operations = {
        name
        for name, value in vars(ScheduleClient).items()
        if callable(value) and not name.startswith("_") and name != "aclose"
    }
    assert operations == {
        "event_groups_list_event_groups",
        "users_get_me",
        "users_get_predefined",
        "ics_get_sport_current_user_schedule",
        "ics_get_event_group_ics_by_alias",
    }
