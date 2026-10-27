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
from src.schedule_assistant.modules.schedule_config.helpers import resolve_selector_map
from src.schedule_assistant.modules.schedule_config.instructor_meetings import count_meetings_by_instructor
from src.schedule_assistant.modules.schedule_config.schemas import (
    ComponentSessionSeries,
    CoursesConfig,
    InstructorConfig,
    RoomConfig,
    ScheduleConfig,
    SectionsConfig,
    SessionOccurrence,
    TermConfig,
    WeeklyPatternSlotEdit,
)
from src.schedule_assistant.modules.schedule_config.semester_windows import resolve_session_window
from src.schedule_assistant.modules.schedule_config.validation import ValidationContext, validate_courses, validate_term
from src.schedule_assistant.modules.schedule_config.weekly_pattern_canonicalization import canonicalize_courses
from src.schedule_assistant.modules.solver.helpers import resource_weeks, scheduling_targets
from src.schedule_assistant.weekday import Weekday


def _range(start: str, end: str) -> TermConfig.DateRange:
    return TermConfig.DateRange(start_date=dtm.date.fromisoformat(start), end_date=dtm.date.fromisoformat(end))


def _config() -> ScheduleConfig:
    return ScheduleConfig.model_validate(
        {
            "term": {
                "name": "Fall",
                "semester": {"start_date": "2026-09-01", "end_date": "2026-10-31"},
                "blocks": [
                    {"id": "first", "name": "First", "start_date": "2026-09-01", "end_date": "2026-09-30"},
                    {"id": "second", "name": "Second", "start_date": "2026-10-01", "end_date": "2026-10-31"},
                ],
                "sections": [
                    {"code": "core", "name": "Core", "programs": [{"code": "BS", "name": "BS", "groups": ["G1"]}]}
                ],
            },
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
    assert ComponentSessionSeries().block_id is None
    term = TermConfig(name="Fall", semester=_range("2026-09-01", "2026-10-31"))
    assert term.blocks == []
    course = _config().courses[0]
    assert "blocks" not in course.model_dump()
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        type(course).model_validate(course.model_dump() | {"blocks": ["first"]})
    with pytest.raises(ValidationError):
        TermConfig.model_validate({"name": "Fall", "semester": term.semester.model_dump(), "blocks": [{"id": "first"}]})


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("id", "", "id must not be empty"),
        ("name", "  ", "name must not be empty"),
        ("id", "second", "is duplicated"),
        ("start_date", dtm.date(2026, 8, 31), "inside term.semester"),
        ("end_date", dtm.date(2026, 8, 31), "on or before"),
        ("end_date", dtm.date(2026, 10, 1), "overlaps"),
    ],
)
def test_block_validation(field, value, message) -> None:
    config = _config()
    setattr(config.term.blocks[0], field, value)
    assert any(message in error for error in validate_term(config.term))


@pytest.mark.parametrize("block_id", ["missing", "", "   "])
def test_session_block_references_are_validated(block_id: str) -> None:
    config = _config()
    session = _sessions(config)[0]
    session.active = None
    session.block_id = block_id
    assert any(".block_id references unknown block" in error for error in _errors(config))


def test_block_and_custom_window_are_mutually_exclusive() -> None:
    config = _config()
    _sessions(config)[0].block_id = "first"
    assert any("block_id and active are mutually exclusive" in error for error in _errors(config))


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        ("2026-09-29", "2026-09-08", "on or before"),
        ("2026-08-31", "2026-09-29", "inside term.semester"),
        ("2026-09-09", "2026-09-09", "no source dates"),
    ],
)
def test_active_window_validation(start, end, message) -> None:
    config = _config()
    _sessions(config)[0].active = _range(start, end)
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
        assert active is not None
        config.term.blocks[0].start_date = active.start_date
        config.term.blocks[0].end_date = active.end_date
        session.active = None
        session.block_id = "first"
    _sessions(config)[0] = ComponentSessionSeries.model_validate(session.model_dump() | change)
    assert any("effective session window" in error for error in _errors(config))


def test_partial_first_week_edit_uses_source_date_not_week_anchor() -> None:
    config = _config()
    session = _sessions(config)[0]
    session.active = _range("2026-09-01", "2026-09-01")
    assert session.weekly_pattern
    session.weekly_pattern[0].edits = [WeeklyPatternSlotEdit(select_week=dtm.date(2026, 8, 31), instructor="other")]
    assert not _errors(config)
    assert count_meetings_by_instructor(config.courses, config.term, ["other"]) == {"other": 1}


def test_block_window_resolves_current_dates_then_intersects_audience() -> None:
    config = _config()
    term = config.term
    term.sections[0].programs[0].semester = _range("2026-08-25", "2026-09-22")
    assert resolve_session_window(term, ["G1"], None, block_id="first") == _range("2026-09-01", "2026-09-22")
    term.blocks[0].start_date = dtm.date(2026, 9, 8)
    assert resolve_session_window(term, ["G1"], None, block_id="first") == _range("2026-09-08", "2026-09-22")
    assert resolve_session_window(term, ["G1"], None, block_id="second") is None
    assert resolve_session_window(term, ["G1"], None) == _range("2026-08-25", "2026-09-22")
    with pytest.raises(ValueError, match="Unknown term block"):
        resolve_session_window(term, ["G1"], None, block_id="missing")
    with pytest.raises(ValueError, match="mutually exclusive"):
        resolve_session_window(term, ["G1"], _range("2026-09-01", "2026-09-22"), block_id="first")
    session = _sessions(config)[0]
    session.active = None
    session.block_id = "second"
    assert any("empty intersection" in error for error in _errors(config))
    courses, sections = _parts(config)
    assert meetings_from_schedule_config(courses, sections, term) == []
    assert len(unplaced_issues_from_schedule_config(courses, sections, term)) == 1


def test_active_intersects_audience_and_null_preserves_program_override() -> None:
    config = _config()
    config.term.sections[0].programs[0].semester = _range("2026-08-25", "2026-09-22")
    courses, sections = _parts(config)
    meetings = meetings_from_schedule_config(courses, sections, config.term)
    assert [date.isoformat() for date in _occurrence_dates(meetings)] == ["2026-09-08", "2026-09-15", "2026-09-22"]
    _sessions(config)[0].active = None
    meetings = meetings_from_schedule_config(courses, sections, config.term)
    assert _occurrence_dates(meetings)[0] == dtm.date(2026, 8, 25)
    assert len(meetings) == 5
    _sessions(config)[0].active = _range("2026-10-01", "2026-10-31")
    assert any("empty intersection" in error for error in _errors(config))
    assert meetings_from_schedule_config(courses, sections, config.term) == []
    assert len(unplaced_issues_from_schedule_config(courses, sections, config.term)) == 1


@pytest.mark.parametrize("block_bound", [False, True])
def test_expansion_booking_ics_export_counts_share_window_alternation_and_edits(block_bound: bool) -> None:
    config = _config()
    session = _sessions(config)[0]
    session.active = _range("2026-09-08", "2026-10-20")
    if block_bound:
        config.term.blocks = [
            config.term.blocks[0].model_copy(
                update={"start_date": session.active.start_date, "end_date": session.active.end_date}
            )
        ]
        session.block_id = "first"
        session.active = None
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
        config.term.blocks[0].start_date = dtm.date(2026, 9, 8)
        config.term.blocks[0].end_date = dtm.date(2026, 9, 29)
        session.active = None
        session.block_id = "first"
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
    first.active = _range("2026-09-01", "2026-09-30")
    second = first.model_copy(deep=True, update={"active": _range("2026-10-01", "2026-10-31")})
    _sessions(config).append(second)
    if block_bound:
        first.block_id, second.block_id = "first", "second"
        first.active = second.active = None
    courses, sections = _parts(config)
    assert not per_week_issues_from_schedule_config(courses, sections, config.term)
    patterns = meetings_from_schedule_config(courses, sections, config.term, expand_weekly=False)
    assert not meetings_overlap(*patterns)
    assert max(meeting.date for meeting in expand_meetings(config)) == dtm.date(2026, 10, 27)
    # Disjoint date ranges can still contain slots in the same teaching week.
    second.block_id = None
    second.active = _range("2026-09-30", "2026-10-31")
    assert second.weekly_pattern
    second.weekly_pattern[0].weekday = Weekday.FRIDAY
    issues = per_week_issues_from_schedule_config(courses, sections, config.term)
    assert [issue.actual_per_week for issue in issues] == [2]
    # Gaps between teaching blocks must not count as zero weekly slots.
    second.active = _range("2026-10-15", "2026-10-31")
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
        _sessions(config)[0].active = None
        _sessions(config)[0].block_id = "first"
    _sessions(config)[0].audience = ["@BS"]
    targets = scheduling_targets(component, resolve_selector_map(config))
    assert targets == ([(["G1"], 0, 1), (["G2"], 0, 1)] if per_group else [(["G1", "G2"], 0, 1)])


@pytest.mark.parametrize("active", [None, _range("2026-09-08", "2026-09-29")])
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
    assert count_meetings_by_instructor(config.courses, config.term, ["teacher"]) == {"teacher": 1}


@pytest.mark.parametrize("block_bound", [False, True])
def test_canonicalization_uses_window_without_changing_other_blocks(block_bound: bool) -> None:
    config = _config()
    first = _sessions(config)[0]
    first.active = _range("2026-09-01", "2026-09-15")
    assert first.weekly_pattern
    first.weekly_pattern[0].edits = [
        WeeklyPatternSlotEdit(select_week=dtm.date(2026, 9, day), instructor="other") for day in [1, 8, 15]
    ]
    second = first.model_copy(deep=True, update={"active": _range("2026-10-01", "2026-10-31")})
    assert second.weekly_pattern
    second.weekly_pattern[0].edits = None
    _sessions(config).append(second)
    if block_bound:
        config.term.blocks[0].end_date = dtm.date(2026, 9, 15)
        first.block_id = "first"
        second.block_id = "second"
        first.active = second.active = None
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
    _sessions(config)[0].active = None
    _sessions(config)[0].block_id = "first"
    response = await authenticated_client.put("/schedule-config/", json=config.model_dump(mode="json"))
    assert response.status_code == 200, response.text
    original_revision = response.headers["etag"]
    saved = (await authenticated_client.get("/schedule-config/")).json()
    assert saved["term"]["blocks"] == config.term.model_dump(mode="json")["blocks"]
    assert "blocks" not in saved["courses"][0]
    active = saved["courses"][0]["components"][0]["sessions"][0]["active"]
    public = (await authenticated_client.get("/timetable")).json()
    assert public["term"]["blocks"] == saved["term"]["blocks"]
    assert public["courses"][0]["blocks"] == ["first"]
    assert public["courses"][0]["components"][0]["sessions"][0]["active"] == active
    schema = (await authenticated_client.get("/openapi.json")).json()["components"]["schemas"]
    assert "blocks" in schema["TermConfig"]["properties"]
    assert "active" in schema["ComponentSessionSeries"]["properties"]
    assert "block_id" in schema["ComponentSessionSeries"]["properties"]
    assert "blocks" not in schema["CourseConfig"]["properties"]
    assert public["courses"][0]["components"][0]["sessions"][0]["block_id"] == "first"
    assert "TermBlock" in schema
    original_series = saved["courses"][0]["components"][0]["sessions"][0]
    courses, sections = _parts(schedule_config_repo.get_assembled())
    before = meetings_from_schedule_config(courses, sections, schedule_config_repo.get_term())
    assert _occurrence_dates(before)[-1] == dtm.date(2026, 9, 29)
    # Moving a term block changes generated dates without rewriting its series.
    term = saved["term"]
    term["blocks"][0]["name"] = "Renamed"
    term["blocks"][0]["end_date"] = "2026-09-20"
    updated = await authenticated_client.put("/schedule-config/term", json=term)
    assert updated.status_code == 200, updated.text
    assert updated.headers["etag"] != original_revision
    course = (await authenticated_client.get("/schedule-config/courses/Algebra")).json()
    assert course["components"][0]["sessions"][0] == original_series
    moved = schedule_config_repo.get_assembled()
    assert [meeting.date for meeting in expand_meetings(moved)][-1] == dtm.date(2026, 9, 15)
    public = (await authenticated_client.get("/timetable")).json()
    assert public["term"]["blocks"][0]["end_date"] == "2026-09-20"
    assert public["courses"][0]["components"][0]["sessions"][0]["block_id"] == "first"
    term["blocks"] = term["blocks"][1:]
    rejected = await authenticated_client.put("/schedule-config/term", json=term)
    assert rejected.status_code == 422
    assert "referenced" in rejected.text
    assert len(schedule_config_repo.get_term().blocks) == 2
    partial = await authenticated_client.put("/schedule-config/", json={"term": {"blocks": term["blocks"]}})
    assert partial.status_code == 422
    course["components"][0]["sessions"][0]["block_id"] = None
    course["components"][0]["sessions"][0]["active"] = None
    updated = await authenticated_client.put("/schedule-config/courses/Algebra", json=course)
    assert updated.status_code == 200, updated.text
    assert "blocks" not in updated.json()
    public = (await authenticated_client.get("/timetable")).json()
    assert public["courses"][0]["blocks"] is None
    assert (await authenticated_client.put("/schedule-config/term", json=term)).status_code == 200
    assert (await authenticated_client.delete("/schedule-config/courses/Algebra")).status_code == 204
    assert (await authenticated_client.post("/schedule-config/courses", json=course)).status_code == 201
    assert "blocks" not in schedule_config_repo.get_assembled().courses[0].model_dump()


@pytest.mark.asyncio
async def test_course_api_creates_series_and_switches_block_custom_and_whole_semester(
    authenticated_client: AsyncClient,
    schedule_config_repo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    config = _config()
    course = config.courses.pop().model_dump(mode="json")
    seeded = await authenticated_client.put("/schedule-config/", json=config.model_dump(mode="json"))
    assert seeded.status_code == 200, seeded.text
    session = course["components"][0]["sessions"][0]
    session["active"] = None
    session["block_id"] = "first"
    created = await authenticated_client.post("/schedule-config/courses", json=course)
    assert created.status_code == 201, created.text
    assert created.json()["components"][0]["sessions"][0]["block_id"] == "first"
    for block_id, active, first_date, last_date in [
        ("second", None, "2026-10-06", "2026-10-27"),
        (None, {"start_date": "2026-09-08", "end_date": "2026-09-15"}, "2026-09-08", "2026-09-15"),
        (None, None, "2026-09-01", "2026-10-27"),
        ("first", None, "2026-09-01", "2026-09-29"),
    ]:
        session["block_id"] = block_id
        session["active"] = active
        updated = await authenticated_client.put("/schedule-config/courses/Algebra", json=course)
        assert updated.status_code == 200, updated.text
        stored = schedule_config_repo.get_assembled()
        assert _sessions(stored)[0].block_id == block_id
        assert _sessions(stored)[0].model_dump(mode="json")["active"] == active
        dates = [meeting.date.isoformat() for meeting in expand_meetings(stored)]
        assert dates[0] == first_date
        assert dates[-1] == last_date
        public = (await authenticated_client.get("/timetable")).json()
        assert public["courses"][0]["blocks"] == ([block_id] if block_id else None)
        assert public["courses"][0]["components"][0]["sessions"][0]["block_id"] == block_id
    # Several block series live under the same logical component, with distinct metadata.
    second = deepcopy(session)
    second["block_id"] = "second"
    course["components"][0]["sessions"].extend([second, deepcopy(second)])
    updated = await authenticated_client.put("/schedule-config/courses/Algebra", json=course)
    assert updated.status_code == 200, updated.text
    public = (await authenticated_client.get("/timetable")).json()["courses"][0]
    assert len(public["components"]) == 1
    assert len(public["components"][0]["sessions"]) == 3
    assert public["blocks"] == ["first", "second"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("block_id", "active", "message"),
    [
        ("unknown", None, "unknown block"),
        ("", None, "unknown block"),
        ("first", {"start_date": "2026-09-08", "end_date": "2026-09-15"}, "mutually exclusive"),
    ],
)
async def test_course_api_rejects_invalid_series_binding_on_create_and_update(
    authenticated_client: AsyncClient,
    schedule_config_repo,
    monkeypatch: pytest.MonkeyPatch,
    block_id,
    active,
    message,
) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    config = _config()
    seeded = await authenticated_client.put("/schedule-config/", json=config.model_dump(mode="json"))
    assert seeded.status_code == 200, seeded.text
    course = config.courses[0].model_dump(mode="json")
    session = course["components"][0]["sessions"][0]
    session.update(block_id=block_id, active=active)
    updated = await authenticated_client.put("/schedule-config/courses/Algebra", json=course)
    assert updated.status_code == 422
    assert message in updated.text
    assert _sessions(schedule_config_repo.get_assembled())[0].block_id is None
    course["name"] = "Invalid"
    created = await authenticated_client.post("/schedule-config/courses", json=course)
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
        _sessions(config)[0].active = None
        _sessions(config)[0].block_id = "first"
    assert (await authenticated_client.put("/schedule-config/", json=config.model_dump(mode="json"))).status_code == 200
    if block_bound:
        blocks = config.term.model_dump(mode="json")["blocks"]
        blocks[0]["end_date"] = "2026-09-01"
        blocks[0]["start_date"] = "2026-09-01"
        sessions = config.courses[0].components[0].sessions
        assert sessions is not None
        session = sessions[0].model_dump(mode="json")
        session["dates_pattern"] = [{"date": "2026-09-08", "start_time": "09:00", "end_time": "10:30"}]
        course = config.courses[0].model_dump(mode="json")
        course["components"][0]["sessions"] = [session]
        updated = await authenticated_client.put("/schedule-config/courses/Algebra", json=course)
        assert updated.status_code == 200, updated.text
        rejected = await authenticated_client.put("/schedule-config/", json={"term": {"blocks": blocks}})
        assert rejected.status_code == 422
        assert "outside the effective session window" in rejected.text
        assert schedule_config_repo.get_term().blocks[0].end_date == dtm.date(2026, 9, 30)
    sections = deepcopy(config.term.model_dump(mode="json")["sections"])
    sections[0]["programs"][0]["semester"] = {"start_date": "2026-10-01", "end_date": "2026-10-31"}
    response = await authenticated_client.put("/schedule-config/", json={"term": {"sections": sections}})
    assert response.status_code == 422
    assert schedule_config_repo.get_term().sections[0].programs[0].semester is None
    response = await authenticated_client.put(
        "/schedule-config/", json={"courses": [config.courses[0].model_dump(mode="json") | {"blocks": ["unknown"]}]}
    )
    assert response.status_code == 422
