import datetime as dtm
import io
from typing import Literal

import icalendar
import pytest
from openpyxl import load_workbook
from pydantic import ValidationError

from src.schedule_assistant.modules.issues.schemas import OccurrencePlacement
from src.schedule_assistant.modules.schedule.domain import meetings_from_schedule_config
from src.schedule_assistant.modules.schedule.export_xlsx import expand_meetings, export_schedule_xlsx
from src.schedule_assistant.modules.schedule.ics import render_calendar
from src.schedule_assistant.modules.schedule_config.schemas import (
    ComponentSessionSeries,
    CourseConfig,
    CoursesConfig,
    SectionsConfig,
    SessionOccurrence,
    WeeklyPatternSlotEdit,
)
from tests.schedule_assistant.test_public_timetable import seed_timetable, timetable_config


def test_notes_live_only_on_courses() -> None:
    empty = CourseConfig(name="X", section_code="core", components=[])
    assert empty.notes == ""  # noqa: PLC1901
    assert empty.moodle_url is None
    with_moodle = empty.model_copy(update={"moodle_url": "https://moodle.example/course/1"})
    assert CourseConfig.model_validate_json(with_moodle.model_dump_json()).moodle_url == with_moodle.moodle_url
    assert "notes" not in ComponentSessionSeries.model_fields
    assert "notes" not in SessionOccurrence.model_fields
    assert "notes" not in WeeklyPatternSlotEdit.model_fields
    with pytest.raises(ValidationError):
        SessionOccurrence.model_validate(
            {"date": "2026-09-07", "start_time": "09:00", "end_time": "10:30", "notes": "Read chapter 2"}
        )
    with pytest.raises(ValidationError):
        WeeklyPatternSlotEdit.model_validate({"select_week": "2026-09-07", "notes": "Read chapter 2"})


def test_course_notes_survive_repository_roundtrip(schedule_data_repo) -> None:
    seed_timetable(schedule_data_repo)
    assert schedule_data_repo.get_assembled().courses[0].notes == "Bring a laptop"


def test_concrete_and_recurring_calendars_show_course_notes() -> None:
    config = timetable_config()
    sections = SectionsConfig(sections=config.term.sections, students_groups=config.students_groups)
    courses = CoursesConfig(courses=config.courses)
    concrete = meetings_from_schedule_config(courses, sections, config.term)
    notes_by_date = {}
    for meeting in concrete:
        assert isinstance(meeting.placement, OccurrencePlacement)
        notes_by_date[meeting.placement.date] = meeting.notes
    assert notes_by_date == {
        dtm.date(2026, 9, 8): "Bring a laptop",
        dtm.date(2026, 9, 15): "Bring a laptop",
        dtm.date(2026, 9, 21): "Bring a laptop",
        dtm.date(2026, 9, 22): "Bring a laptop",
    }
    recurring = meetings_from_schedule_config(courses, sections, config.term, expand_weekly=False)
    calendar = icalendar.Calendar.from_ical(render_calendar("Timetable", [("g1", meeting) for meeting in recurring]))
    events = calendar.walk("VEVENT")
    base = next(event for event in events if event.get("RRULE"))
    assert "Bring a laptop" in str(base["DESCRIPTION"])
    overrides = {event.decoded("RECURRENCE-ID").date(): event for event in events if event.get("RECURRENCE-ID")}
    assert set(overrides) == {dtm.date(2026, 9, 21)}
    assert "Bring a laptop" in str(overrides[dtm.date(2026, 9, 21)]["DESCRIPTION"])


@pytest.mark.parametrize("layout", ["groups", "compact_groups", "calendar"])
def test_xlsx_export_shows_course_notes(layout: Literal["groups", "compact_groups", "calendar"]) -> None:
    config = timetable_config()
    assert [meeting.notes for meeting in expand_meetings(config)] == ["Bring a laptop"] * 4
    config.term.sections[0].default_layout = layout
    content, _filename = export_schedule_xlsx(config)
    workbook = load_workbook(io.BytesIO(content), rich_text=True)
    text = "\n".join(str(cell.value) for sheet in workbook for row in sheet for cell in row if cell.value is not None)
    assert "Bring a laptop" in text
