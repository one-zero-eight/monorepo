import datetime as dtm
from collections.abc import Callable
from typing import cast

import icalendar
import pytest
from httpx import AsyncClient

from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from src.schedule_assistant.modules.schedule_config.schemas import (
    ComponentSessionSeries,
    CourseConfig,
    InstructorConfig,
    RoomConfig,
    ScheduleConfigUpdate,
    SectionConfig,
    SessionOccurrence,
    StudentsGroups,
    TermConfig,
    TermPartialUpdate,
    TermPeriod,
)
from src.schedule_assistant.modules.terms.repository import TermRepository
from src.schedule_assistant.modules.terms.schemas import TermCreate, TermStatus
from src.schedule_assistant.storage import open_session
from tests.conftest_auth import MakeUserToken
from tests.schedule_assistant.terms import TERM, TERM_ID, make_term

MODERATOR = "test@test.com"
STUDENT = "student@innopolis.university"
TEACHER = "teacher@innopolis.ru"


def _in_term[T](term_id: str, action: Callable[[ScheduleConfigRepository], T]) -> T:
    with open_session() as session:
        result = action(ScheduleConfigRepository(session, term_id))
        session.commit()
        return result


def _create_term(term_id: str, start: dtm.date, end: dtm.date, status: TermStatus) -> None:
    with open_session() as session:
        TermRepository(session).create(
            TermCreate(id=term_id, name=term_id, semester={"start_date": start, "end_date": end}, status=status)
        )
        session.commit()


def _seed_term(term_id: str, name: str, start: dtm.date, end: dtm.date, course: str, meeting: dtm.date) -> None:
    """One English group with STUDENT, one instructor TEACHER and one meeting of `course` on `meeting`."""
    term = make_term(
        name=name,
        semester=TermConfig.DateRange(start_date=start, end_date=end),
        periods=[
            TermPeriod(id="block_1", name="Block 1", start_date=start, end_date=end),
            TermPeriod(id="english", name="English", start_date=start, end_date=end),
        ],
        sections=[
            SectionConfig(
                code="english",
                name="English",
                programs=[
                    SectionConfig.SectionProgram(
                        code="ENGLISH",
                        name="English",
                        groups=["B25-01"],
                        period="english",
                    )
                ],
            )
        ],
    )
    update = ScheduleConfigUpdate(
        term=TermPartialUpdate.model_validate(term.model_dump()),
        rooms=[RoomConfig.Room(id="101", name="Room 101", capacity=30)],
        instructors=[InstructorConfig.Instructor(id=TEACHER, email=TEACHER, name_en="Teacher")],
        students_groups=[StudentsGroups(code="B25-01", name="B25-01", students=[STUDENT])],
        courses=[
            CourseConfig(
                name=course,
                section_code="english",
                components=[
                    CourseConfig.Component(
                        tag="class",
                        audience=["B25-01"],
                        sessions=[
                            ComponentSessionSeries(
                                audience=["B25-01"],
                                dates_pattern=[
                                    SessionOccurrence(
                                        date=meeting,
                                        start_time=dtm.time(9, 0),
                                        end_time=dtm.time(10, 30),
                                        room="101",
                                        instructor=TEACHER,
                                    )
                                ],
                            )
                        ],
                    )
                ],
            )
        ],
    )
    _in_term(term_id, lambda repo: repo.set_config(update))


@pytest.fixture
def moderator_headers(inh_accounts_key_set: None, make_user_token: MakeUserToken) -> dict[str, str]:
    """A real token of MODERATOR for endpoints where authentication is optional."""
    return {"Authorization": f"Bearer {make_user_token('moderator-1', MODERATOR)}"}


@pytest.fixture
def as_moderator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", [MODERATOR])


@pytest.fixture
def as_student(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["other@innopolis.ru"])


@pytest.mark.asyncio
async def test_moderator_creates_lists_publishes_and_deletes_terms(
    authenticated_client: AsyncClient,
    fastapi_test_client: AsyncClient,
    schedule_config_repo: ScheduleConfigRepository,
    moderator_headers: dict[str, str],
    as_moderator: None,
) -> None:
    created = await authenticated_client.post(
        "/terms/",
        json={
            "id": "spring-2027",
            "name": "Spring 2027",
            "semester": {"start_date": "2027-01-12", "end_date": "2027-05-20"},
        },
    )
    assert created.status_code == 201
    assert created.json() == {
        "id": "spring-2027",
        "name": "Spring 2027",
        "status": "hidden",
        "semester": {"start_date": "2027-01-12", "end_date": "2027-05-20"},
        "teaching_window": {"start_date": "2027-01-12", "end_date": "2027-05-20"},
    }
    duplicate = await authenticated_client.post(
        "/terms/",
        json={"id": "spring-2027", "name": "Again", "semester": {"start_date": "2027-01-12", "end_date": "2027-05-20"}},
    )
    assert duplicate.status_code == 409
    invalid_id = await authenticated_client.post(
        "/terms/",
        json={"id": "Spring 2027", "name": "Bad", "semester": {"start_date": "2027-01-12", "end_date": "2027-05-20"}},
    )
    assert invalid_id.status_code == 422

    listed = await fastapi_test_client.get("/terms/", headers=moderator_headers)
    assert [term["id"] for term in listed.json()] == [TERM_ID, "spring-2027"]
    assert [term["id"] for term in (await fastapi_test_client.get("/terms/")).json()] == [TERM_ID]

    preliminary = await authenticated_client.patch("/terms/spring-2027", json={"status": "preliminary"})
    assert preliminary.json()["status"] == "preliminary"
    assert (await authenticated_client.get("/terms/spring-2027/schedule-config/term")).json()["name"] == "Spring 2027"

    assert (await authenticated_client.delete("/terms/spring-2027")).status_code == 204
    assert (await fastapi_test_client.get("/terms/spring-2027", headers=moderator_headers)).status_code == 404
    assert (await authenticated_client.get("/terms/spring-2027/schedule-config/")).status_code == 404


@pytest.mark.asyncio
async def test_term_management_requires_moderator(
    authenticated_client: AsyncClient, schedule_config_repo: ScheduleConfigRepository, as_student: None
) -> None:
    body = {
        "id": "spring-2027",
        "name": "Spring 2027",
        "semester": {"start_date": "2027-01-12", "end_date": "2027-05-20"},
    }
    assert (await authenticated_client.post("/terms/", json=body)).status_code == 403
    assert (await authenticated_client.patch(f"/terms/{TERM_ID}", json={"status": "hidden"})).status_code == 403
    assert (await authenticated_client.delete(f"/terms/{TERM_ID}")).status_code == 403


@pytest.mark.asyncio
async def test_hidden_term_is_visible_only_to_moderators(
    authenticated_client: AsyncClient,
    fastapi_test_client: AsyncClient,
    schedule_config_repo: ScheduleConfigRepository,
    moderator_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _create_term("spring-2027", dtm.date(2027, 1, 12), dtm.date(2027, 5, 20), TermStatus.HIDDEN)

    assert [term["id"] for term in (await fastapi_test_client.get("/terms/")).json()] == [TERM_ID]
    assert (await fastapi_test_client.get("/terms/spring-2027")).status_code == 404
    assert (await fastapi_test_client.get("/terms/spring-2027/timetable")).status_code == 404
    assert (await fastapi_test_client.get(f"{TERM}/timetable")).status_code == 200

    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["other@innopolis.ru"])
    listed = await fastapi_test_client.get("/terms/", headers=moderator_headers)
    assert [term["id"] for term in listed.json()] == [TERM_ID]
    assert (await authenticated_client.get("/terms/spring-2027/schedule-config/")).status_code == 404
    assert (await authenticated_client.get("/terms/spring-2027/schedule-config/courses")).status_code == 404

    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", [MODERATOR])
    listed = await fastapi_test_client.get("/terms/", headers=moderator_headers)
    assert [term["id"] for term in listed.json()] == [TERM_ID, "spring-2027"]
    assert (await fastapi_test_client.get("/terms/spring-2027", headers=moderator_headers)).status_code == 200
    preview = await fastapi_test_client.get("/terms/spring-2027/timetable", headers=moderator_headers)
    assert preview.status_code == 200
    assert (await authenticated_client.get("/terms/spring-2027/schedule-config/")).status_code == 200


@pytest.mark.asyncio
async def test_terms_keep_separate_resources_and_revisions(
    authenticated_client: AsyncClient, schedule_config_repo: ScheduleConfigRepository, as_moderator: None
) -> None:
    _seed_term(TERM_ID, "Fall 2026", dtm.date(2026, 8, 24), dtm.date(2026, 12, 27), "Calculus", dtm.date(2026, 9, 7))
    _create_term("spring-2027", dtm.date(2027, 1, 12), dtm.date(2027, 5, 20), TermStatus.PUBLISHED)

    spring = await authenticated_client.get("/terms/spring-2027/schedule-config/")
    assert spring.headers["ETag"] == '"0"'
    assert spring.json()["courses"] == []
    assert spring.json()["rooms"] == []

    room = await authenticated_client.post(
        "/terms/spring-2027/schedule-config/rooms", json={"id": "101", "name": "Spring room", "capacity": 10}
    )
    assert room.status_code == 201
    assert room.headers["ETag"] == '"1"'
    fall_room = await authenticated_client.get(f"{TERM}/schedule-config/rooms/101")
    assert fall_room.json()["name"] == "Room 101"
    assert [
        course["name"] for course in (await authenticated_client.get(f"{TERM}/schedule-config/courses")).json()
    ] == ["Calculus"]


@pytest.mark.asyncio
async def test_copied_term_gets_settings_and_people_without_dates_or_courses(
    authenticated_client: AsyncClient, schedule_config_repo: ScheduleConfigRepository, as_moderator: None
) -> None:
    _seed_term(TERM_ID, "Fall 2026", dtm.date(2026, 8, 24), dtm.date(2026, 12, 27), "Calculus", dtm.date(2026, 9, 7))

    created = await authenticated_client.post(
        "/terms/",
        json={
            "id": "spring-2027",
            "name": "Spring 2027",
            "semester": {"start_date": "2027-01-12", "end_date": "2027-05-20"},
            "copy_from": TERM_ID,
        },
    )
    assert created.status_code == 201

    copied = (await authenticated_client.get("/terms/spring-2027/schedule-config/")).json()
    assert copied["term"]["name"] == "Spring 2027"
    assert copied["term"]["periods"] == [
        {"id": "main", "name": "Main", "name_ru": "Основной", "start_date": "2027-01-12", "end_date": "2027-05-20"}
    ]
    assert copied["term"]["main_period"] == "main"
    source = schedule_config_repo.get_term()
    assert source is not None
    assert copied["term"]["time_grids"] == source.model_dump(mode="json")["time_grids"]
    assert copied["term"]["sections"][0]["programs"][0]["groups"] == ["B25-01"]
    assert copied["term"]["sections"][0]["programs"][0]["period"] is None
    assert [room["id"] for room in copied["rooms"]] == ["101"]
    assert [instructor["id"] for instructor in copied["instructors"]] == [TEACHER]
    assert copied["students_groups"][0]["students"] == [STUDENT]
    assert copied["courses"] == []

    await authenticated_client.put(
        "/terms/spring-2027/schedule-config/rooms/101", json={"id": "101", "name": "Renamed", "capacity": 30}
    )
    assert (await authenticated_client.get(f"{TERM}/schedule-config/rooms/101")).json()["name"] == "Room 101"

    missing_source = await authenticated_client.post(
        "/terms/",
        json={
            "id": "summer-2027",
            "name": "Summer 2027",
            "semester": {"start_date": "2027-06-01", "end_date": "2027-08-01"},
            "copy_from": "missing",
        },
    )
    assert missing_source.status_code == 404


@pytest.mark.asyncio
async def test_calendar_integration_merges_visible_terms(
    fastapi_test_client: AsyncClient,
    schedule_config_repo: ScheduleConfigRepository,
    service_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_term(TERM_ID, "Fall 2026", dtm.date(2026, 8, 24), dtm.date(2026, 12, 27), "Calculus", dtm.date(2026, 9, 7))
    _create_term("spring-2027", dtm.date(2027, 1, 12), dtm.date(2027, 5, 20), TermStatus.PRELIMINARY)
    _seed_term(
        "spring-2027", "Spring 2027", dtm.date(2027, 1, 12), dtm.date(2027, 5, 20), "Analysis", dtm.date(2027, 2, 1)
    )
    _create_term("summer-2027", dtm.date(2027, 6, 1), dtm.date(2027, 8, 1), TermStatus.HIDDEN)
    _seed_term("summer-2027", "Summer 2027", dtm.date(2027, 6, 1), dtm.date(2027, 8, 1), "Hidden", dtm.date(2027, 6, 7))

    response = await fastapi_test_client.get(
        "/integration/event-groups/english-b25-01/schedule.ics", headers=service_headers
    )
    assert response.status_code == 200
    events = [cast(icalendar.Event, event) for event in icalendar.Calendar.from_ical(response.content).walk("VEVENT")]
    assert sorted(str(event["summary"]) for event in events) == ["Analysis (class)", "Calculus (class)"]

    aliases = (await fastapi_test_client.get("/integration/event-groups", headers=service_headers)).json()
    assert [group["alias"] for group in aliases["event_groups"]] == ["english-b25-01", f"teacher-{TEACHER}"]

    def today(day: dtm.date) -> None:
        moment = dtm.datetime.combine(day, dtm.time(9), tzinfo=dtm.UTC)
        monkeypatch.setattr("src.schedule_assistant.dependencies.utcnow", lambda: moment)

    today(dtm.date(2027, 3, 1))
    predefined = await fastapi_test_client.get(f"/integration/users/{STUDENT}/predefined", headers=service_headers)
    assert predefined.json() == {"event_groups": ["english-b25-01"]}

    today(dtm.date(2027, 6, 1))
    predefined = await fastapi_test_client.get(f"/integration/users/{STUDENT}/predefined", headers=service_headers)
    assert predefined.json() == {"event_groups": []}
