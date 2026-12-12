"""Schedule Assistant's signed HTTP S2S/AI surface, privacy and term visibility."""

import pytest
from httpx import AsyncClient

from src.schedule_assistant.modules.schedule_config.schemas import SectionsConfig
from src.schedule_assistant.modules.terms.repository import TermRepository
from src.schedule_assistant.modules.terms.schemas import TermStatus
from src.schedule_assistant.storage import open_session
from tests.auth_contract import service_scopes
from tests.schedule_assistant.terms import TERM, TERM_ID
from tests.schedule_assistant.test_public_timetable import assert_no_private_fields, seed_timetable

ACTOR_ID = "507f1f77bcf86cd799439011"
OTHER_ID = "507f1f77bcf86cd799439012"
ACTOR_EMAIL = "guard-author@innopolis.university"
AI = "schedule-assistant/ai-tools"
S2S = "schedule-assistant/s2s"


@pytest.fixture
def actor_schedule(schedule_data_repo, during_seeded_term):
    stored = seed_timetable(schedule_data_repo)
    stored.students_groups[0].students = [ACTOR_EMAIL, "private@innopolis.ru"]
    schedule_data_repo.set_sections(
        SectionsConfig(sections=stored.term.sections, students_groups=stored.students_groups)
    )
    return schedule_data_repo


@pytest.fixture
def ai_headers(inh_accounts_key_set, make_service_token):
    return {"Authorization": f"Bearer {make_service_token(AI, actor=ACTOR_ID)}"}


@pytest.mark.asyncio
async def test_ai_timetable_matches_public_projection_and_groups_use_current_accounts_email(
    fastapi_test_client: AsyncClient, actor_schedule, ai_headers
):
    public = await fastapi_test_client.get(f"{TERM}/timetable")
    response = await fastapi_test_client.get(f"{TERM}/timetable", headers=ai_headers)
    assert response.status_code == 200
    assert response.json() == public.json()
    assert_no_private_fields(response.json())
    assert "private@innopolis.ru" not in response.text

    groups = await fastapi_test_client.get(
        f"{TERM}/me/student-groups", params={"email": "other@innopolis.ru"}, headers=ai_headers
    )
    assert groups.status_code == 200
    assert groups.json() == ["G1"]


@pytest.mark.asyncio
async def test_ai_cannot_preview_hidden_terms_even_as_moderator(
    fastapi_test_client: AsyncClient, actor_schedule, ai_headers, auth_header_factory, monkeypatch
):
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", [ACTOR_EMAIL])
    with open_session() as session:
        TermRepository(session).set_status(TERM_ID, TermStatus.HIDDEN)
        session.commit()
    user_headers = auth_header_factory(ACTOR_ID, ACTOR_EMAIL)
    for path in (f"{TERM}/timetable", f"{TERM}/me/student-groups"):
        assert (await fastapi_test_client.get(path, headers=ai_headers)).status_code == 404
        assert (await fastapi_test_client.get(path, headers=user_headers)).status_code == 200
    assert (await fastapi_test_client.get(f"{TERM}/timetable")).status_code == 404


@pytest.mark.parametrize(
    ("scope", "actor", "expected"),
    [
        (AI, ACTOR_ID, 200),
        (AI, None, 403),
        (S2S, ACTOR_ID, 403),
        ("users", ACTOR_ID, 401),
        ("parser", ACTOR_ID, 401),
        ("schedule/ai-tools", ACTOR_ID, 401),
        ("schedule-assistant/bot", ACTOR_ID, 403),
        ("schedule-assistant/ai-tools:me", None, 401),
    ],
)
@pytest.mark.parametrize("endpoint", ["timetable", "me/student-groups"])
@pytest.mark.asyncio
async def test_ai_receiver_enforces_profiles_and_bound_actor(
    fastapi_test_client: AsyncClient,
    actor_schedule,
    inh_accounts_key_set,
    make_service_token,
    scope,
    actor,
    expected,
    endpoint,
):
    headers = {"Authorization": f"Bearer {make_service_token(scope, actor=actor)}"}
    response = await fastapi_test_client.get(f"{TERM}/{endpoint}", headers=headers)
    assert response.status_code == expected


@pytest.mark.parametrize(
    "path",
    [
        "/me",
        "/terms/",
        TERM,
        f"{TERM}/schedule/my-groups",
        f"{TERM}/schedule-config/",
        f"{TERM}/schedule-config/instructors",
    ],
)
@pytest.mark.asyncio
async def test_ai_does_not_inherit_extra_group_config_or_moderator_operations(
    fastapi_test_client: AsyncClient, actor_schedule, ai_headers, path, monkeypatch
):
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", [ACTOR_EMAIL])
    response = await fastapi_test_client.get(path, headers=ai_headers)
    assert response.status_code == 403


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("POST", "/terms/", {"id": "forbidden"}),
        ("PATCH", TERM, {"status": "hidden"}),
        ("DELETE", TERM, None),
    ],
)
@pytest.mark.asyncio
async def test_ai_cannot_mutate_terms_even_as_moderator(
    fastapi_test_client: AsyncClient, actor_schedule, ai_headers, method, path, body, monkeypatch
):
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", [ACTOR_EMAIL])
    response = await fastapi_test_client.request(method, path, json=body, headers=ai_headers)
    assert response.status_code == 403


@pytest.mark.parametrize("caller", ["schedule", "other-service"])
@pytest.mark.asyncio
async def test_s2s_can_read_explicit_email_targets_without_impersonation(
    fastapi_test_client: AsyncClient, actor_schedule, inh_accounts_key_set, make_service_token, caller
):
    headers = {"Authorization": f"Bearer {make_service_token(S2S, sub=caller)}"}
    groups = await fastapi_test_client.get(f"/s2s/users/{ACTOR_EMAIL}/groups", headers=headers)
    assert groups.status_code == 200
    assert groups.json() == {"student_groups": [{"code": "G1", "name": "Group one"}], "taught_groups": []}
    assert "private@innopolis.ru" not in groups.text
    headers = {"Authorization": f"Bearer {make_service_token(S2S, actor=ACTOR_ID)}"}
    for endpoint in ("groups", "predefined"):
        own = await fastapi_test_client.get(f"/s2s/users/{ACTOR_EMAIL}/{endpoint}", headers=headers)
        assert own.status_code == 200
        foreign = await fastapi_test_client.get(f"/s2s/users/other@example.com/{endpoint}", headers=headers)
        assert foreign.status_code == 403
    assert (await fastapi_test_client.get("/s2s/event-groups", headers=headers)).status_code == 403


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("GET", "/integration/event-groups", None),
        ("GET", f"/integration/users/{ACTOR_EMAIL}/groups", None),
        ("GET", f"/integration/users/{ACTOR_EMAIL}/predefined", None),
        ("GET", "/integration/event-groups/group/schedule.ics", None),
        ("POST", "/integration/event-groups/schedule.ics", {"aliases": []}),
    ],
)
@pytest.mark.asyncio
async def test_obsolete_assistant_machine_urls_are_not_aliases(
    fastapi_test_client: AsyncClient, service_headers, method, path, body
):
    response = await fastapi_test_client.request(method, path, json=body, headers=service_headers)
    assert response.status_code == 404


def test_exact_receiving_surface_is_published_from_runtime_policy(fastapi_app):
    schema = fastapi_app.openapi()
    marked = {
        (method, path): service_scopes(operation)
        for path, methods in schema["paths"].items()
        for method, operation in methods.items()
        if service_scopes(operation)
    }
    assert marked == {
        ("get", "/s2s/event-groups"): [S2S],
        ("get", "/s2s/users/{email}/predefined"): [S2S],
        ("get", "/s2s/users/{email}/groups"): [S2S],
        ("get", "/s2s/event-groups/{alias}/schedule.ics"): [S2S],
        ("post", "/s2s/event-groups/schedule.ics"): [S2S],
        ("get", "/terms/{term_id}/timetable"): [AI],
        ("get", "/terms/{term_id}/me/student-groups"): [AI],
    }
