import datetime as dtm
from copy import deepcopy

import icalendar
import pytest
from httpx import AsyncClient
from pydantic import ValidationError

from src.schedule_assistant.modules.bookings.match import iter_payload_occurrences
from src.schedule_assistant.modules.issues.booking_slots import build_bookable_slots
from src.schedule_assistant.modules.issues.meetings import unplaced_issues_from_schedule_config
from src.schedule_assistant.modules.issues.per_week import per_week_issues_from_schedule_config
from src.schedule_assistant.modules.issues.placement import iter_concrete_dates, meetings_overlap
from src.schedule_assistant.modules.issues.schemas import OccurrencePlacement, ScheduledMeeting
from src.schedule_assistant.modules.schedule.domain import meetings_from_schedule_config
from src.schedule_assistant.modules.schedule.export_xlsx import expand_meetings
from src.schedule_assistant.modules.schedule.ics import render_calendar
from src.schedule_assistant.modules.schedule.placement import placement_status
from src.schedule_assistant.modules.schedule.schemas import PlacementStatus
from src.schedule_assistant.modules.schedule_config.helpers import resolve_selector_map
from src.schedule_assistant.modules.schedule_config.instructor_meetings import count_meetings_by_instructor
from src.schedule_assistant.modules.schedule_config.schemas import (
    ComponentSessionSeries,
    CoursesConfig,
    InstructorConfig,
    PeriodRef,
    RoomConfig,
    ScheduleConfig,
    SectionsConfig,
    SessionOccurrence,
    TermConfig,
    TermPeriod,
    WeeklyPatternSlotEdit,
)
from src.schedule_assistant.modules.schedule_config.semester_windows import resolve_session_window
from src.schedule_assistant.modules.schedule_config.validation import ValidationContext, validate_courses, validate_term
from src.schedule_assistant.modules.schedule_config.weekly_pattern_canonicalization import canonicalize_courses
from src.schedule_assistant.modules.solver.helpers import resource_weeks, scheduling_targets
from src.schedule_assistant.weekday import Weekday
from tests.schedule_assistant.terms import TERM, make_term, term_payload


def _range(start: str, end: str) -> TermConfig.DateRange:
    return TermConfig.DateRange(start_date=dtm.date.fromisoformat(start), end_date=dtm.date.fromisoformat(end))


def _set_program_period(term: TermConfig, start: str, end: str) -> None:
    window = _range(start, end)
    term.periods = [
        *term.periods,
        TermPeriod(id="audience", name="Audience", start_date=window.start_date, end_date=window.end_date),
    ]
    term.sections[0].programs[0].period = "audience"


def _active(start: str, end: str) -> TermConfig.DateRange:
    return _range(start, end)


def _config() -> ScheduleConfig:
    return ScheduleConfig.model_validate(
        {
            "term": term_payload(
                "Fall",
                {"start_date": "2026-09-01", "end_date": "2026-10-31"},
                periods=[
                    {"id": "first", "name": "First", "start_date": "2026-09-01", "end_date": "2026-09-30"},
                    {"id": "second", "name": "Second", "start_date": "2026-10-01", "end_date": "2026-10-31"},
                ],
                sections=[
                    {"code": "core", "name": "Core", "programs": [{"code": "BS", "name": "BS", "groups": ["G1"]}]}
                ],
            ),
            "rooms": [{"id": "108", "name": "108", "capacity": 30}],
            "instructors": [{"id": "teacher"}, {"id": "other"}],
            "students_groups": [{"code": "G1"}],
            "courses": [
                {
                    "name": "Algebra",
                    "section_code": "core",
                    "components": [
                        {
                            "tag": "lec",
                            "audience": ["G1"],
                            "per_week": 1,
                            "instructor_pool": ["teacher"],
                            "sessions": [
                                {
                                    "audience": ["G1"],
                                    "active": {"start_date": "2026-09-08", "end_date": "2026-09-29"},
                                    "weekly_pattern": [
                                        {
                                            "weekday": "TUESDAY",
                                            "start_time": "09:00",
                                            "end_time": "10:30",
                                            "room": "108",
                                            "instructor": "teacher",
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    )


def _parts(config: ScheduleConfig) -> tuple[CoursesConfig, SectionsConfig]:
    return CoursesConfig(courses=config.courses), SectionsConfig(
        sections=config.term.sections, students_groups=config.students_groups
    )


def _sessions(config: ScheduleConfig) -> list[ComponentSessionSeries]:
    sessions = config.courses[0].components[0].sessions
    assert sessions
    return sessions


def _occurrence_dates(meetings: list[ScheduledMeeting]) -> list[dtm.date]:
    dates = []
    for meeting in meetings:
        assert isinstance(meeting.placement, OccurrencePlacement)
        dates.append(meeting.placement.date)
    return dates


def _errors(config: ScheduleConfig) -> list[str]:
    courses, sections = _parts(config)
    return validate_courses(
        courses,
        ValidationContext(
            term=config.term,
            courses=courses,
            sections=sections,
            rooms=RoomConfig(rooms=config.rooms),
            instructors=InstructorConfig(instructors=config.instructors),
        ),
    )


def test_schema_defaults_and_required_block_fields() -> None:
    assert ComponentSessionSeries().active is None
    term = make_term(name="Fall", semester=_range("2026-09-01", "2026-10-31"))
    assert [period.id for period in term.periods] == ["main"]
    course = _config().courses[0]
    assert "periods" not in course.model_dump()
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        type(course).model_validate(course.model_dump() | {"periods": ["first"]})
    with pytest.raises(ValidationError, match="main_period 'missing' is not in periods"):
        TermConfig.model_validate(term.model_dump() | {"main_period": "missing"})
    with pytest.raises(ValidationError, match="main_time_grid 'missing' is not in time_grids"):
        TermConfig.model_validate(term.model_dump() | {"main_time_grid": "missing"})


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("id", "", "id must not be empty"),
        ("name", "  ", "name must not be empty"),
        ("id", "second", "is duplicated"),
        ("end_date", dtm.date(2026, 8, 31), "on or before"),
    ],
)
def test_period_validation(field, value, message) -> None:
    config = _config()
    setattr(config.term.periods[1], field, value)
    assert any(message in error for error in validate_term(config.term))


@pytest.mark.parametrize(
    "active",
    [
        "first",
        {},
        {"start_date": "2026-09-01"},
        {"start_date": {"period": "first"}, "end_date": "2026-09-29"},
        {"period": "first", "start_date": "2026-09-01", "end_date": "2026-09-29"},
        {"start_date": "not-a-date", "end_date": "2026-09-29"},
    ],
)
def test_session_active_shape_is_validated(active) -> None:
    with pytest.raises(ValidationError):
        ComponentSessionSeries.model_validate({"active": active})


def test_unknown_block_selector_is_rejected() -> None:
    config = _config()
    _sessions(config)[0].active = PeriodRef(period="missing")
    assert any("Unknown term period" in error for error in _errors(config))


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        ("2026-09-29", "2026-09-08", "is after end"),
        ("2026-08-31", "2026-09-29", "inside the term periods"),
        ("2026-09-09", "2026-09-09", "no source dates"),
    ],
)
def test_active_window_validation(start, end, message) -> None:
    config = _config()
    _sessions(config)[0].active = _active(start, end)
    assert any(message in error for error in _errors(config))


@pytest.mark.parametrize(
    "change",
    [
        {"dates_pattern": [{"date": "2026-09-30", "start_time": "09:00", "end_time": "10:30"}]},
        {
            "weekly_pattern": [
                {
                    "weekday": "TUESDAY",
                    "start_time": "09:00",
                    "end_time": "10:30",
                    "edits": [{"select_week": "2026-09-01", "cancel": True}],
                }
            ]
        },
        {
            "weekly_pattern": [
                {
                    "weekday": "TUESDAY",
                    "start_time": "09:00",
                    "end_time": "10:30",
                    "edits": [{"select_week": "2026-09-08", "date": "2026-09-30"}],
                }
            ]
        },
    ],
)
@pytest.mark.parametrize("block_bound", [False, True])
def test_occurrences_and_edit_sources_and_destinations_must_fit_window(change, block_bound: bool) -> None:
    config = _config()
    session = _sessions(config)[0]
    if block_bound:
        active = session.active
        assert isinstance(active, TermConfig.DateRange)
        config.term.periods[1].start_date = active.start_date
        config.term.periods[1].end_date = active.end_date
        session.active = PeriodRef(period="first")
    _sessions(config)[0] = ComponentSessionSeries.model_validate(session.model_dump() | change)
    assert any("effective session window" in error for error in _errors(config))


def test_partial_first_week_edit_uses_source_date_not_week_anchor() -> None:
    config = _config()
    session = _sessions(config)[0]
    session.active = _active("2026-09-01", "2026-09-01")
    assert session.weekly_pattern
    session.weekly_pattern[0].edits = [WeeklyPatternSlotEdit(select_week=dtm.date(2026, 8, 31), instructor="other")]
    assert not _errors(config)
    assert count_meetings_by_instructor(config.courses, config.term, ["other"]) == {"other": 1}


def test_block_window_resolves_current_dates_then_intersects_audience() -> None:
    config = _config()
    term = config.term
    _set_program_period(term, "2026-08-25", "2026-09-22")
    assert resolve_session_window(term, ["G1"], PeriodRef(period="first")) == _range("2026-09-01", "2026-09-22")
    term.periods[1].start_date = dtm.date(2026, 9, 8)
    assert resolve_session_window(term, ["G1"], PeriodRef(period="first")) == _range("2026-09-08", "2026-09-22")
    assert resolve_session_window(term, ["G1"], PeriodRef(period="second")) is None
    assert resolve_session_window(term, ["G1"], None) == _range("2026-08-25", "2026-09-22")
    with pytest.raises(ValueError, match="Unknown term period"):
        resolve_session_window(term, ["G1"], PeriodRef(period="missing"))
    session = _sessions(config)[0]
    session.active = PeriodRef(period="second")
    assert any("empty intersection" in error for error in _errors(config))
    courses, sections = _parts(config)
    assert meetings_from_schedule_config(courses, sections, term) == []
    assert len(unplaced_issues_from_schedule_config(courses, sections, term)) == 1


def test_active_intersects_audience_and_null_preserves_program_override() -> None:
    config = _config()
    _set_program_period(config.term, "2026-08-25", "2026-09-22")
    courses, sections = _parts(config)
    meetings = meetings_from_schedule_config(courses, sections, config.term)
    assert [date.isoformat() for date in _occurrence_dates(meetings)] == ["2026-09-08", "2026-09-15", "2026-09-22"]
    _sessions(config)[0].active = None
    meetings = meetings_from_schedule_config(courses, sections, config.term)
    assert _occurrence_dates(meetings)[0] == dtm.date(2026, 8, 25)
    assert len(meetings) == 5
    _sessions(config)[0].active = _active("2026-10-01", "2026-10-31")
    assert any("empty intersection" in error for error in _errors(config))
    assert meetings_from_schedule_config(courses, sections, config.term) == []
    assert len(unplaced_issues_from_schedule_config(courses, sections, config.term)) == 1


@pytest.mark.parametrize("block_bound", [False, True])
def test_expansion_booking_ics_export_counts_share_window_alternation_and_edits(block_bound: bool) -> None:
    config = _config()
    session = _sessions(config)[0]
    session.active = _active("2026-09-08", "2026-10-20")
    if block_bound:
        assert isinstance(session.active, TermConfig.DateRange)
        config.term.periods = [
            config.term.periods[0],
            config.term.periods[1].model_copy(
                update={
                    "start_date": session.active.start_date,
                    "end_date": session.active.end_date,
                }
            ),
        ]
        session.active = PeriodRef(period="first")
    assert session.weekly_pattern
    session.weekly_pattern[0] = session.weekly_pattern[0].model_validate(
        session.weekly_pattern[0].model_dump()
        | {
            "alternation": {"anchor_week": "2026-09-01"},
            "edits": [
                {"select_week": "2026-09-15", "cancel": True},
                {"select_week": "2026-09-29", "date": "2026-09-30", "instructor": "other"},
                {"select_week": "2026-09-08", "date": "2026-09-09"},
            ],
        }
    )
    assert not _errors(config)
    courses, sections = _parts(config)
    expected = [dtm.date(2026, 9, 30), dtm.date(2026, 10, 13)]
    concrete = meetings_from_schedule_config(courses, sections, config.term)
    assert _occurrence_dates(concrete) == expected
    assert [meeting.date for meeting in expand_meetings(config)] == expected
    slots = build_bookable_slots(courses, sections, config.term, {"108"})
    assert sorted(start.date() for slot in slots for start, _ in iter_payload_occurrences(slot.payload)) == expected
    assert count_meetings_by_instructor(config.courses, config.term, ["teacher", "other"]) == {"teacher": 1, "other": 1}
    patterns = meetings_from_schedule_config(courses, sections, config.term, expand_weekly=False)
    assert list(iter_concrete_dates(patterns[0], start_date=expected[0], end_date=expected[0])) == expected[:1]
    calendar = icalendar.Calendar.from_ical(render_calendar("Blocks", [("group", meeting) for meeting in patterns]))
    events = calendar.walk("VEVENT")
    base = next(event for event in events if "RRULE" in event)
    assert base.decoded("DTSTART").date() == dtm.date(2026, 9, 15)
    rule = base["RRULE"]
    assert isinstance(rule, icalendar.vRecur)
    assert rule["INTERVAL"] == [2]
    assert rule["UNTIL"][0].astimezone(dtm.timezone(dtm.timedelta(hours=3))).date() == dtm.date(2026, 10, 20)
    assert len(events) == 2


@pytest.mark.parametrize("block_bound", [False, True])
def test_explicit_occurrences_remain_visible_but_invalid_dates_cannot_be_booked(block_bound: bool) -> None:
    config = _config()
    session = _sessions(config)[0]
    if block_bound:
        config.term.periods[1].start_date = dtm.date(2026, 9, 8)
        config.term.periods[1].end_date = dtm.date(2026, 9, 29)
        session.active = PeriodRef(period="first")
    session.weekly_pattern = None
    session.dates_pattern = [
        SessionOccurrence(
            date=dtm.date(2026, 9, day),
            start_time=dtm.time(9),
            end_time=dtm.time(10, 30),
            room="108",
            instructor="teacher",
        )
        for day in [1, 8, 29, 30]
    ]
    courses, sections = _parts(config)
    expected = [dtm.date(2026, 9, 8), dtm.date(2026, 9, 29)]
    assert _occurrence_dates(meetings_from_schedule_config(courses, sections, config.term)) == [
        occurrence.date for occurrence in session.dates_pattern
    ]
    assert any("outside the effective session window" in error for error in _errors(config))
    assert [meeting.date for meeting in expand_meetings(config)] == expected
    assert count_meetings_by_instructor(config.courses, config.term, ["teacher"]) == {"teacher": 2}
    slots = build_bookable_slots(courses, sections, config.term, {"108"})
    assert [start.date() for slot in slots for start, _ in iter_payload_occurrences(slot.payload)] == expected
    session.dates_pattern = session.dates_pattern[:1]
    assert len(unplaced_issues_from_schedule_config(courses, sections, config.term)) == 1


@pytest.mark.parametrize("block_bound", [False, True])
def test_split_series_concurrency_counts_respect_windows(block_bound: bool) -> None:
    config = _config()
    first = _sessions(config)[0]
    first.active = _active("2026-09-01", "2026-09-30")
    second = first.model_copy(deep=True, update={"active": _active("2026-10-01", "2026-10-31")})
    _sessions(config).append(second)
    if block_bound:
        first.active = PeriodRef(period="first")
        second.active = PeriodRef(period="second")
    courses, sections = _parts(config)
    assert not per_week_issues_from_schedule_config(courses, sections, config.term)
    patterns = meetings_from_schedule_config(courses, sections, config.term, expand_weekly=False)
    assert not meetings_overlap(*patterns)
    assert max(meeting.date for meeting in expand_meetings(config)) == dtm.date(2026, 10, 27)
    # Disjoint date ranges can still contain slots in the same teaching week.
    second.active = _active("2026-09-30", "2026-10-31")
    assert second.weekly_pattern
    second.weekly_pattern[0].weekday = Weekday.FRIDAY
    issues = per_week_issues_from_schedule_config(courses, sections, config.term)
    assert [issue.actual_per_week for issue in issues] == [2]
    # Gaps between teaching blocks must not count as zero weekly slots.
    second.active = _active("2026-10-15", "2026-10-31")
    assert not per_week_issues_from_schedule_config(courses, sections, config.term)


@pytest.mark.parametrize("per_group", [False, True])
@pytest.mark.parametrize("block_bound", [False, True])
def test_solver_targets_expand_selectors_and_split_shared_window_audiences(per_group: bool, block_bound: bool) -> None:
    config = _config()
    config.term.sections[0].programs[0].groups.append("G2")
    component = config.courses[0].components[0]
    component.audience = ["@BS"]
    component.per_group = per_group
    if block_bound:
        _sessions(config)[0].active = PeriodRef(period="first")
    _sessions(config)[0].audience = ["@BS"]
    targets = scheduling_targets(component, resolve_selector_map(config))
    assert targets == ([(["G1"], 0, 1), (["G2"], 0, 1)] if per_group else [(["G1", "G2"], 0, 1)])


@pytest.mark.parametrize("active", [None, _active("2026-09-08", "2026-09-29")])
@pytest.mark.parametrize("weekly_pattern", [None, []])
def test_dates_only_solver_targets_never_invent_weekly_slots(active, weekly_pattern) -> None:
    config = _config()
    session = _sessions(config)[0]
    session.active = active
    session.weekly_pattern = weekly_pattern
    session.dates_pattern = [
        SessionOccurrence(date=dtm.date(2026, 9, 8), start_time=dtm.time(9), end_time=dtm.time(10, 30))
    ]
    assert scheduling_targets(config.courses[0].components[0], resolve_selector_map(config)) == []


def test_empty_solver_phase_has_no_collision_resources() -> None:
    assert resource_weeks(()) == ()
    assert resource_weeks(None) == (None,)
    assert resource_weeks((dtm.date(2026, 9, 7),)) == (dtm.date(2026, 9, 7),)


def test_placement_ignores_short_boundary_weeks_but_detects_a_missing_template() -> None:
    config = _config()
    component = config.courses[0].components[0]
    component.per_week = 2
    session = _sessions(config)[0]
    session.active = _active("2026-09-03", "2026-09-29")
    assert session.weekly_pattern
    session.weekly_pattern.append(session.weekly_pattern[0].model_copy(update={"weekday": Weekday.FRIDAY}))
    courses, sections = _parts(config)
    progress = placement_status(courses, sections, config.term)["Algebra"][0]
    assert (progress.status, progress.placed, progress.required) == (PlacementStatus.COVERED, 2, 2)
    assert not per_week_issues_from_schedule_config(courses, sections, config.term)
    session.weekly_pattern.pop()
    progress = placement_status(courses, sections, config.term)["Algebra"][0]
    assert (progress.status, progress.placed) == (PlacementStatus.PARTIAL, 1)
    assert [i.actual_per_week for i in per_week_issues_from_schedule_config(courses, sections, config.term)] == [1]


def test_placement_counts_semester_occurrences_independently_of_selected_block() -> None:
    config = _config()
    component = config.courses[0].components[0]
    component.per_week = None
    component.per_semester = 5
    session = _sessions(config)[0]
    assert session.weekly_pattern
    session.weekly_pattern[0].edits = [WeeklyPatternSlotEdit(select_week=dtm.date(2026, 9, 8), cancel=True)]
    session.dates_pattern = [
        SessionOccurrence(date=dtm.date(2026, 9, 9), start_time=dtm.time(9), end_time=dtm.time(10))
    ]
    courses, sections = _parts(config)
    for selected in (None, _range("2026-10-01", "2026-10-31")):
        progress = placement_status(courses, sections, config.term, selected)["Algebra"][0]
        assert (progress.status, progress.placed, progress.required) == (PlacementStatus.PARTIAL, 4, 5)


@pytest.mark.asyncio
async def test_placement_api_returns_component_and_group_status_for_selected_block(
    authenticated_client: AsyncClient,
    schedule_config_repo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    config = _config()
    config.term.sections[0].programs[0].groups.append("G2")
    config.students_groups.append(config.students_groups[0].model_copy(update={"code": "G2"}))
    component = config.courses[0].components[0]
    component.per_group = True
    component.audience = ["@BS"]
    response = await authenticated_client.put(f"{TERM}/schedule-config/", json=config.model_dump(mode="json"))
    assert response.status_code == 200, response.text
    path = f"{TERM}/schedule/placement-status"
    response = await authenticated_client.get(path)
    assert response.status_code == 200, response.text
    progress = response.json()["Algebra"][0]
    assert progress["status"] == "partial"
    assert progress["by_group"] == {
        "G1": {"status": "covered", "placed": 1, "required": 1},
        "G2": {"status": "empty", "placed": 0, "required": 1},
    }
    response = await authenticated_client.get(path, params={"start_date": "2026-10-01", "end_date": "2026-10-31"})
    assert response.json()["Algebra"][0]["status"] == "empty"
    assert (await authenticated_client.get(path, params={"start_date": "2026-10-01"})).status_code == 422


def test_per_week_contract_counts_configured_slots_despite_alternation_and_cancellation() -> None:
    config = _config()
    session = _sessions(config)[0]
    assert session.weekly_pattern
    session.weekly_pattern[0] = session.weekly_pattern[0].model_validate(
        session.weekly_pattern[0].model_dump()
        | {
            "alternation": {"anchor_week": "2026-09-08"},
            "edits": [{"select_week": "2026-09-08", "cancel": True}],
        }
    )
    courses, sections = _parts(config)
    assert not per_week_issues_from_schedule_config(courses, sections, config.term)
    assert placement_status(courses, sections, config.term)["Algebra"][0].status == PlacementStatus.COVERED
    assert count_meetings_by_instructor(config.courses, config.term, ["teacher"]) == {"teacher": 1}


@pytest.mark.parametrize("block_bound", [False, True])
def test_canonicalization_uses_window_without_changing_other_blocks(block_bound: bool) -> None:
    config = _config()
    first = _sessions(config)[0]
    first.active = _active("2026-09-01", "2026-09-15")
    assert first.weekly_pattern
    first.weekly_pattern[0].edits = [
        WeeklyPatternSlotEdit(select_week=dtm.date(2026, 9, day), instructor="other") for day in [1, 8, 15]
    ]
    second = first.model_copy(deep=True, update={"active": _active("2026-10-01", "2026-10-31")})
    assert second.weekly_pattern
    second.weekly_pattern[0].edits = None
    _sessions(config).append(second)
    if block_bound:
        config.term.periods[1].end_date = dtm.date(2026, 9, 15)
        first.active = PeriodRef(period="first")
        second.active = PeriodRef(period="second")
    before = expand_meetings(config)
    config.courses, _ = canonicalize_courses(config.courses, config.term)
    assert expand_meetings(config) == before
    first, second = _sessions(config)
    assert first.weekly_pattern
    assert second.weekly_pattern
    assert first.weekly_pattern[0].instructor == "other"
    assert first.weekly_pattern[0].edits is None
    assert second.weekly_pattern[0].instructor == "teacher"


@pytest.mark.asyncio
async def test_crud_persists_blocks_and_windows_and_public_contract(
    authenticated_client: AsyncClient,
    schedule_config_repo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    config = _config()
    _sessions(config)[0].active = PeriodRef(period="first")
    response = await authenticated_client.put(f"{TERM}/schedule-config/", json=config.model_dump(mode="json"))
    assert response.status_code == 200, response.text
    original_revision = response.headers["etag"]
    saved = (await authenticated_client.get(f"{TERM}/schedule-config/")).json()
    assert saved["term"]["periods"] == config.term.model_dump(mode="json")["periods"]
    assert "periods" not in saved["courses"][0]
    active = saved["courses"][0]["components"][0]["sessions"][0]["active"]
    public = (await authenticated_client.get(f"{TERM}/timetable")).json()
    assert public["term"]["periods"] == saved["term"]["periods"]
    assert public["courses"][0]["periods"] == ["first"]
    assert public["courses"][0]["components"][0]["sessions"][0]["active"] == active
    schema = (await authenticated_client.get("/openapi.json")).json()["components"]["schemas"]
    assert "periods" in schema["TermConfig"]["properties"]
    assert "active" in schema["ComponentSessionSeries"]["properties"]
    assert "block_id" not in schema["ComponentSessionSeries"]["properties"]
    assert "periods" not in schema["CourseConfig"]["properties"]
    assert public["courses"][0]["components"][0]["sessions"][0]["active"] == {"period": "first"}
    assert "TermPeriod" in schema
    original_series = saved["courses"][0]["components"][0]["sessions"][0]
    courses, sections = _parts(schedule_config_repo.get_assembled())
    before = meetings_from_schedule_config(courses, sections, schedule_config_repo.get_term())
    assert _occurrence_dates(before)[-1] == dtm.date(2026, 9, 29)
    # Moving a term block changes generated dates without rewriting its series.
    term = saved["term"]
    term["periods"][1]["name"] = "Renamed"
    term["periods"][1]["end_date"] = "2026-09-20"
    updated = await authenticated_client.put(f"{TERM}/schedule-config/term", json=term)
    assert updated.status_code == 200, updated.text
    assert updated.headers["etag"] != original_revision
    course = (await authenticated_client.get(f"{TERM}/schedule-config/courses/Algebra")).json()
    assert course["components"][0]["sessions"][0] == original_series
    moved = schedule_config_repo.get_assembled()
    assert [meeting.date for meeting in expand_meetings(moved)][-1] == dtm.date(2026, 9, 15)
    public = (await authenticated_client.get(f"{TERM}/timetable")).json()
    assert public["term"]["periods"][1]["end_date"] == "2026-09-20"
    assert public["courses"][0]["components"][0]["sessions"][0]["active"] == original_series["active"]
    term["periods"] = [term["periods"][0], *term["periods"][2:]]
    rejected = await authenticated_client.put(f"{TERM}/schedule-config/term", json=term)
    assert rejected.status_code == 422
    assert "referenced" in rejected.text
    assert len(schedule_config_repo.get_term().periods) == 3
    partial = await authenticated_client.put(f"{TERM}/schedule-config/", json={"term": {"periods": term["periods"]}})
    assert partial.status_code == 422
    course["components"][0]["sessions"][0]["active"] = None
    updated = await authenticated_client.put(f"{TERM}/schedule-config/courses/Algebra", json=course)
    assert updated.status_code == 200, updated.text
    assert "periods" not in updated.json()
    public = (await authenticated_client.get(f"{TERM}/timetable")).json()
    assert public["courses"][0]["periods"] is None
    assert (await authenticated_client.put(f"{TERM}/schedule-config/term", json=term)).status_code == 200
    assert (await authenticated_client.delete(f"{TERM}/schedule-config/courses/Algebra")).status_code == 204
    assert (await authenticated_client.post(f"{TERM}/schedule-config/courses", json=course)).status_code == 201
    assert "periods" not in schedule_config_repo.get_assembled().courses[0].model_dump()


@pytest.mark.asyncio
async def test_course_api_creates_series_and_switches_block_custom_and_whole_semester(
    authenticated_client: AsyncClient,
    schedule_config_repo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    config = _config()
    course = config.courses.pop().model_dump(mode="json")
    seeded = await authenticated_client.put(f"{TERM}/schedule-config/", json=config.model_dump(mode="json"))
    assert seeded.status_code == 200, seeded.text
    session = course["components"][0]["sessions"][0]
    session["active"] = {"period": "first"}
    created = await authenticated_client.post(f"{TERM}/schedule-config/courses", json=course)
    assert created.status_code == 201, created.text
    assert created.json()["components"][0]["sessions"][0]["active"] == session["active"]
    for active, blocks, first_date, last_date in [
        ({"period": "second"}, ["second"], "2026-10-06", "2026-10-27"),
        ({"start_date": "2026-09-08", "end_date": "2026-09-15"}, None, "2026-09-08", "2026-09-15"),
        (None, None, "2026-09-01", "2026-10-27"),
        ({"period": "first"}, ["first"], "2026-09-01", "2026-09-29"),
    ]:
        session["active"] = active
        updated = await authenticated_client.put(f"{TERM}/schedule-config/courses/Algebra", json=course)
        assert updated.status_code == 200, updated.text
        stored = schedule_config_repo.get_assembled()
        assert _sessions(stored)[0].model_dump(mode="json")["active"] == active
        dates = [meeting.date.isoformat() for meeting in expand_meetings(stored)]
        assert dates[0] == first_date
        assert dates[-1] == last_date
        public = (await authenticated_client.get(f"{TERM}/timetable")).json()
        assert public["courses"][0]["periods"] == blocks
        assert public["courses"][0]["components"][0]["sessions"][0]["active"] == active
    # Several block series live under the same logical component, with distinct metadata.
    second = deepcopy(session)
    second["active"] = {"period": "second"}
    course["components"][0]["sessions"].extend([second, deepcopy(second)])
    updated = await authenticated_client.put(f"{TERM}/schedule-config/courses/Algebra", json=course)
    assert updated.status_code == 200, updated.text
    public = (await authenticated_client.get(f"{TERM}/timetable")).json()["courses"][0]
    assert len(public["components"]) == 1
    assert len(public["components"][0]["sessions"]) == 3
    assert public["periods"] == ["first", "second"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("active", "message"),
    [
        ({"period": "unknown"}, "Unknown term period"),
        ({"start_date": "not-a-boundary", "end_date": "2026-09-15"}, "validation error"),
    ],
)
async def test_course_api_rejects_invalid_series_binding_on_create_and_update(
    authenticated_client: AsyncClient,
    schedule_config_repo,
    monkeypatch: pytest.MonkeyPatch,
    active,
    message,
) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    config = _config()
    seeded = await authenticated_client.put(f"{TERM}/schedule-config/", json=config.model_dump(mode="json"))
    assert seeded.status_code == 200, seeded.text
    course = config.courses[0].model_dump(mode="json")
    session = course["components"][0]["sessions"][0]
    session["active"] = active
    updated = await authenticated_client.put(f"{TERM}/schedule-config/courses/Algebra", json=course)
    assert updated.status_code == 422
    assert message in updated.text
    assert _sessions(schedule_config_repo.get_assembled())[0].active is not None
    course["name"] = "Invalid"
    created = await authenticated_client.post(f"{TERM}/schedule-config/courses", json=course)
    assert created.status_code == 422
    assert message in created.text
    assert schedule_config_repo.get_course("Invalid") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("block_bound", [False, True])
async def test_term_and_section_updates_cannot_invalidate_session_windows(
    authenticated_client: AsyncClient,
    schedule_config_repo,
    monkeypatch: pytest.MonkeyPatch,
    block_bound: bool,
) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    config = _config()
    if block_bound:
        _sessions(config)[0].active = PeriodRef(period="first")
    assert (
        await authenticated_client.put(f"{TERM}/schedule-config/", json=config.model_dump(mode="json"))
    ).status_code == 200
    if block_bound:
        periods = config.term.model_dump(mode="json")["periods"]
        periods[1]["end_date"] = "2026-09-01"
        periods[1]["start_date"] = "2026-09-01"
        sessions = config.courses[0].components[0].sessions
        assert sessions is not None
        session = sessions[0].model_dump(mode="json")
        session["dates_pattern"] = [{"date": "2026-09-08", "start_time": "09:00", "end_time": "10:30"}]
        course = config.courses[0].model_dump(mode="json")
        course["components"][0]["sessions"] = [session]
        updated = await authenticated_client.put(f"{TERM}/schedule-config/courses/Algebra", json=course)
        assert updated.status_code == 200, updated.text
        rejected = await authenticated_client.put(f"{TERM}/schedule-config/", json={"term": {"periods": periods}})
        assert rejected.status_code == 422
        assert "outside the effective session window" in rejected.text
        assert schedule_config_repo.get_term().periods[1].end_date == dtm.date(2026, 9, 30)
    sections = deepcopy(config.term.model_dump(mode="json")["sections"])
    sections[0]["programs"][0]["period"] = "october"
    october = {"id": "october", "name": "October", "start_date": "2026-10-01", "end_date": "2026-10-31"}
    response = await authenticated_client.put(
        f"{TERM}/schedule-config/", json={"term": {"periods": [october], "sections": sections}}
    )
    assert response.status_code == 422
    assert schedule_config_repo.get_term().sections[0].programs[0].period is None
    response = await authenticated_client.put(
        f"{TERM}/schedule-config/",
        json={"courses": [config.courses[0].model_dump(mode="json") | {"periods": ["unknown"]}]},
    )
    assert response.status_code == 422
