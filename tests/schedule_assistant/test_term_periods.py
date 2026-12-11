import datetime as dtm

import pytest
from httpx import AsyncClient

from src.schedule_assistant.modules.schedule.domain import meetings_from_schedule_config
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from src.schedule_assistant.modules.schedule_config.schemas import (
    ComponentSessionSeries,
    CourseConfig,
    CoursesConfig,
    PeriodRef,
    ScheduleConfig,
    SectionConfig,
    SectionsConfig,
    SessionOccurrence,
    StudentsGroups,
    TermConfig,
    TermPeriod,
    TermTimeGrid,
    TermTimeSlot,
    WeeklyPatternSlot,
)
from src.schedule_assistant.weekday import Weekday
from tests.schedule_assistant.terms import TERM, TERM_ID, make_term

MFAI_SLOTS = [
    TermTimeSlot(start_time=dtm.time(9, 30), end_time=dtm.time(11, 0)),
    TermTimeSlot(start_time=dtm.time(11, 10), end_time=dtm.time(12, 40)),
]


def _mfai_in_fall() -> ScheduleConfig:
    """Fall 2026 with university trimester dates and MFAI, whose semester runs until late January."""
    return ScheduleConfig(
        term=make_term(
            name="Fall 2026",
            semester=TermConfig.DateRange(start_date=dtm.date(2026, 8, 24), end_date=dtm.date(2026, 12, 27)),
            days=[Weekday.MONDAY, Weekday.TUESDAY, Weekday.WEDNESDAY, Weekday.THURSDAY, Weekday.FRIDAY],
            periods=[
                TermPeriod(
                    id="mfai_1",
                    name="MFAI semester 1",
                    name_ru="МФАИ, 1 семестр",
                    start_date=dtm.date(2026, 9, 1),
                    end_date=dtm.date(2027, 1, 25),
                )
            ],
            time_grids=[
                TermTimeGrid(
                    id="mfai",
                    name="MFAI",
                    name_ru="МФАИ",
                    days=[Weekday.FRIDAY, Weekday.SATURDAY],
                    time_slots=MFAI_SLOTS,
                )
            ],
            sections=[
                SectionConfig(
                    code="core",
                    name="Core",
                    programs=[
                        SectionConfig.SectionProgram(code="BS_Y1", name="BS Year 1", groups=["B26-01"]),
                        SectionConfig.SectionProgram(
                            code="MFAI", name="MFAI", groups=["MFAI-01"], period="mfai_1", time_grid="mfai"
                        ),
                    ],
                )
            ],
        ),
        students_groups=[StudentsGroups(code="B26-01"), StudentsGroups(code="MFAI-01")],
        courses=[
            CourseConfig(
                name="Calculus",
                section_code="core",
                components=[
                    CourseConfig.Component(
                        tag="lec",
                        audience=["@MFAI"],
                        sessions=[
                            ComponentSessionSeries(
                                audience=["@MFAI"],
                                dates_pattern=[
                                    SessionOccurrence(
                                        date=dtm.date(2027, 1, 15),
                                        start_time=dtm.time(9, 30),
                                        end_time=dtm.time(11, 0),
                                    )
                                ],
                            )
                        ],
                    )
                ],
            )
        ],
    )


@pytest.fixture
def as_moderator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])


@pytest.mark.asyncio
async def test_mfai_period_extends_the_term_and_keeps_its_own_slots(
    authenticated_client: AsyncClient,
    fastapi_test_client: AsyncClient,
    schedule_config_repo: ScheduleConfigRepository,
    as_moderator: None,
) -> None:
    saved = await authenticated_client.put(f"{TERM}/schedule-config/", json=_mfai_in_fall().model_dump(mode="json"))
    assert saved.status_code == 200, saved.text

    summary = (await fastapi_test_client.get(f"/terms/{TERM_ID}")).json()
    assert summary["semester"] == {"start_date": "2026-08-24", "end_date": "2026-12-27"}
    assert summary["teaching_window"] == {"start_date": "2026-08-24", "end_date": "2027-01-25"}

    timetable = (await fastapi_test_client.get(f"{TERM}/timetable")).json()
    assert timetable["term"]["periods"][1:] == [
        {
            "id": "mfai_1",
            "name": "MFAI semester 1",
            "name_ru": "МФАИ, 1 семестр",
            "start_date": "2026-09-01",
            "end_date": "2027-01-25",
        }
    ]
    assert timetable["term"]["time_grids"][1]["days"] == ["FRIDAY", "SATURDAY"]
    assert timetable["term"]["time_grids"][1]["time_slots"] == [
        {"start_time": "09:30:00", "end_time": "11:00:00"},
        {"start_time": "11:10:00", "end_time": "12:40:00"},
    ]
    programs = timetable["term"]["sections"][0]["programs"]
    assert [(program["period"], program["time_grid"]) for program in programs] == [(None, None), ("mfai_1", "mfai")]

    config = schedule_config_repo.get_assembled()
    meetings = meetings_from_schedule_config(
        CoursesConfig(courses=config.courses),
        SectionsConfig(sections=config.term.sections, students_groups=config.students_groups),
        term=config.term,
    )
    assert [getattr(meeting.placement, "date", None) for meeting in meetings] == [dtm.date(2027, 1, 15)]


@pytest.mark.asyncio
async def test_referenced_periods_and_time_grids_cannot_be_removed(
    authenticated_client: AsyncClient,
    schedule_config_repo: ScheduleConfigRepository,
    as_moderator: None,
) -> None:
    config = _mfai_in_fall()
    assert (
        await authenticated_client.put(f"{TERM}/schedule-config/", json=config.model_dump(mode="json"))
    ).status_code == 200
    term = config.term.model_dump(mode="json")

    removed = term | {"periods": term["periods"][:1], "time_grids": term["time_grids"][:1]}
    response = await authenticated_client.put(f"{TERM}/schedule-config/term", json=removed)
    assert response.status_code == 422
    assert "references unknown term period 'mfai_1'" in response.text
    assert "references unknown term time grid 'mfai'" in response.text

    stored = schedule_config_repo.get_term()
    assert stored is not None
    assert stored.periods[1].end_date == dtm.date(2027, 1, 25)


def test_weekly_slots_follow_the_days_of_every_time_grid() -> None:
    """MFAI studies on Saturdays although the main grid ends on Friday."""
    config = _mfai_in_fall()
    assert config.term.teaching_days == [
        Weekday.MONDAY,
        Weekday.TUESDAY,
        Weekday.WEDNESDAY,
        Weekday.THURSDAY,
        Weekday.FRIDAY,
        Weekday.SATURDAY,
    ]
    sessions = config.courses[0].components[0].sessions
    assert sessions is not None
    sessions[0] = ComponentSessionSeries(
        audience=["@MFAI"],
        active=PeriodRef(period="mfai_1"),
        weekly_pattern=[
            WeeklyPatternSlot(weekday=Weekday.SATURDAY, start_time=dtm.time(9, 30), end_time=dtm.time(11, 0))
        ],
    )
    meetings = meetings_from_schedule_config(
        CoursesConfig(courses=config.courses),
        SectionsConfig(sections=config.term.sections, students_groups=config.students_groups),
        term=config.term,
    )
    dates = [getattr(meeting.placement, "date", None) for meeting in meetings]
    assert dates[0] == dtm.date(2026, 9, 5)
    assert dates[-1] == dtm.date(2027, 1, 23)
    assert all(date is not None and date.weekday() == 5 for date in dates)

    # A Saturday slot assigned to a university-only audience does not become active just because MFAI teaches then.
    sessions[0].audience = ["@BS_Y1"]
    assert (
        meetings_from_schedule_config(
            CoursesConfig(courses=config.courses),
            SectionsConfig(sections=config.term.sections, students_groups=config.students_groups),
            term=config.term,
        )
        == []
    )
