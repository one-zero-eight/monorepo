"""Public timetable whitelist, deliberately independent of editor/config models."""

import datetime as dtm
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.schedule_assistant.group_language import GroupLanguage
from src.schedule_assistant.weekday import Weekday


class PublicTimetableModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, use_attribute_docstrings=True)


class PublicDateRange(PublicTimetableModel):
    start_date: dtm.date
    end_date: dtm.date


class PublicTimeSlot(PublicTimetableModel):
    start_time: dtm.time
    end_time: dtm.time


class PublicTermPeriod(PublicDateRange):
    id: str
    name: str
    name_ru: str | None = None


class PublicTermTimeGrid(PublicTimetableModel):
    id: str
    name: str
    name_ru: str | None = None
    days: list[Weekday]
    time_slots: list[PublicTimeSlot]


class PublicTrack(PublicTimetableModel):
    code: str
    name: str
    language: GroupLanguage | None = None
    groups: list[str] = Field(default_factory=list)


class PublicProgram(PublicTimetableModel):
    code: str
    name: str
    language: GroupLanguage | None = None
    tracks: list[PublicTrack] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)
    period: str | None = None
    "Id of term.periods; null uses term.main_period"
    time_grid: str | None = None
    "Id of term.time_grids; null uses term.main_time_grid"


class PublicSection(PublicTimetableModel):
    code: str
    name: str
    name_ru: str | None = None
    default_layout: Literal["groups", "compact_groups", "calendar"] | None = None
    programs: list[PublicProgram] = Field(default_factory=list)


class PublicTerm(PublicTimetableModel):
    name: str
    periods: list[PublicTermPeriod]
    main_period: str
    time_grids: list[PublicTermTimeGrid]
    main_time_grid: str
    starting_day: Weekday
    sections: list[PublicSection] = Field(default_factory=list)


class PublicRoom(PublicTimetableModel):
    id: str
    name: str
    capacity: int | None = None


class PublicInstructor(PublicTimetableModel):
    id: str
    name_en: str | None = None
    "Full English display name, usually given name then family name (e.g. Alex Kim). Preserve preferred order."
    name_ru: str | None = None
    "Full Russian display name, usually family name, given name and optional patronymic (e.g. Ким Алексей Иванович)."
    email: str | None = None
    alias: str | None = None
    position: str | None = None


class PublicStudentGroup(PublicTimetableModel):
    code: str
    name: str | None = None


class PublicWeeklyAlternation(PublicTimetableModel):
    anchor_week: dtm.date


class PublicWeeklyPatternSlotEdit(PublicTimetableModel):
    select_week: dtm.date
    cancel: bool = False
    date: dtm.date | None = None
    start_time: dtm.time | None = None
    end_time: dtm.time | None = None
    room: str | None = None
    instructor: str | list[str] | None = None


class PublicWeeklyPatternSlot(PublicTimetableModel):
    weekday: Weekday
    start_time: dtm.time
    end_time: dtm.time
    room: str | None = None
    instructor: str | list[str] | None = None
    alternation: PublicWeeklyAlternation | None = None
    edits: list[PublicWeeklyPatternSlotEdit] | None = None


class PublicSessionOccurrence(PublicTimetableModel):
    date: dtm.date
    start_time: dtm.time
    end_time: dtm.time
    room: str | None = None
    instructor: str | list[str] | None = None


class PublicPeriodRef(PublicTimetableModel):
    period: str


class PublicComponentSessionSeries(PublicTimetableModel):
    audience: list[str] = Field(default_factory=list)
    active: PublicDateRange | PublicPeriodRef | None = None
    "Explicit dates or a term period; null uses the periods of the audience programs."
    weekly_pattern: list[PublicWeeklyPatternSlot] | None = None
    dates_pattern: list[PublicSessionOccurrence] | None = None


class PublicComponent(PublicTimetableModel):
    tag: str
    audience: list[str] = Field(default_factory=list)
    sessions: list[PublicComponentSessionSeries] | None = None


class PublicCourseInstructor(PublicTimetableModel):
    id: str
    role: str


class PublicCourse(PublicTimetableModel):
    name: str
    color: str | None = None
    section_code: str
    periods: list[str] | None = None
    "Distinct period ids referenced by session active windows; null if none."
    short_name: str | None = None
    name_ru: str | None = None
    short_name_ru: str | None = None
    notes: str = ""
    "Public notes shown on every meeting of the course."
    moodle_url: str | None = None
    "Optional Moodle course URL."
    instructors: list[PublicCourseInstructor] = Field(default_factory=list)
    components: list[PublicComponent]


class PublicTimetable(PublicTimetableModel):
    term: PublicTerm
    rooms: list[PublicRoom] = Field(default_factory=list)
    instructors: list[PublicInstructor] = Field(default_factory=list)
    students_groups: list[PublicStudentGroup] = Field(default_factory=list)
    courses: list[PublicCourse] = Field(default_factory=list)
