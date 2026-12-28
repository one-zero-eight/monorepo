import datetime as dtm
import re
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.schedule_assistant.weekday import Weekday


class SettingBaseModel(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True, extra="forbid", populate_by_name=True)


class InstructorSlotPreferenceLevel(StrEnum):
    PREFERRED = "preferred"
    NEUTRAL = "neutral"
    DISCOURAGED = "discouraged"
    BANNED = "banned"


class InstructorSlotPreferenceEntry(SettingBaseModel):
    weekday: Weekday
    "Teaching weekday for this preference cell"
    start_time: dtm.time
    "Slot start time; must match a term time_slots entry"
    level: InstructorSlotPreferenceLevel
    "Preference level for this weekday+slot cell"


class TermTimeSlot(SettingBaseModel):
    start_time: dtm.time
    "Slot start time"
    end_time: dtm.time
    "Slot end time"


class RoomAttributeDef(SettingBaseModel):
    key: str
    "Attribute key stored in room.features"
    type: Literal["boolean", "string", "number", "enum", "list"]
    "Value type for this attribute"
    hint: str | None = None
    "Short hint shown next to the attribute in the room editor"
    enum_values: list[str] = Field(default_factory=list)
    "Allowed values when type is enum; ignored otherwise"


class TermPeriod(SettingBaseModel):
    """Named teaching window: the main dates of the term, a block, or the dates of a program (for example, MFAI)."""

    id: str
    "Stable period identifier referenced by the term, section programs and session series"
    name: str
    "English period display name"
    name_ru: str | None = None
    "Russian period display name"
    start_date: dtm.date
    "Inclusive period start date"
    end_date: dtm.date
    "Inclusive period end date"


DEFAULT_TEACHING_DAYS = [
    Weekday.MONDAY,
    Weekday.TUESDAY,
    Weekday.WEDNESDAY,
    Weekday.THURSDAY,
    Weekday.FRIDAY,
    Weekday.SATURDAY,
]
"Teaching days of the main time grid of a new term"

DEFAULT_TIME_SLOTS = [
    TermTimeSlot(start_time=dtm.time(9, 0), end_time=dtm.time(10, 30)),
    TermTimeSlot(start_time=dtm.time(10, 40), end_time=dtm.time(12, 10)),
    TermTimeSlot(start_time=dtm.time(12, 40), end_time=dtm.time(14, 10)),
    TermTimeSlot(start_time=dtm.time(14, 20), end_time=dtm.time(15, 50)),
    TermTimeSlot(start_time=dtm.time(16, 0), end_time=dtm.time(17, 30)),
    TermTimeSlot(start_time=dtm.time(17, 40), end_time=dtm.time(19, 10)),
    TermTimeSlot(start_time=dtm.time(19, 20), end_time=dtm.time(20, 50)),
]
"Teaching slots of the main time grid of a new term"


class TermTimeGrid(SettingBaseModel):
    """Named teaching days and slots: the main grid of the term or the grid of a program (for example, MFAI)."""

    id: str
    "Stable time grid identifier referenced by the term and section programs"
    name: str
    "English time grid display name"
    name_ru: str | None = None
    "Russian time grid display name"
    days: list[Weekday]
    "Teaching weekdays of this grid"
    time_slots: list[TermTimeSlot]
    "Teaching slots of this grid"


class TermConfig(SettingBaseModel):
    class DateRange(SettingBaseModel):
        start_date: dtm.date
        "Inclusive range start date in ISO format (YYYY-MM-DD)"
        end_date: dtm.date
        "Inclusive range end date in ISO format (YYYY-MM-DD)"

    name: str
    "Academic term name (for example, Fall 2025)"
    periods: list[TermPeriod]
    "Named teaching windows; programs reference them as program.period, session series as active: {period: <id>}"
    main_period: str
    "Id of the period with the main dates of the term; programs without their own period study in it"
    time_grids: list[TermTimeGrid]
    "Named teaching days and slots; programs reference them as program.time_grid"
    main_time_grid: str
    "Id of the time grid of programs without their own grid; instructor preferences use it"
    starting_day: Weekday = Weekday.MONDAY
    "First day of the week: week numbering and every-two-weeks alternation start from it"
    sections: list[SectionConfig] = Field(default_factory=list)
    "Section-based hierarchy from dtsn.yaml"
    instructor_positions: list[str] = Field(default_factory=list)
    "Allowed instructor.position values (staff titles); empty means unrestricted"
    course_instructor_roles: list[str] = Field(default_factory=list)
    "Allowed course.instructors[].role values (subject roles); empty means unrestricted"
    course_component_tags: list[str] = Field(default_factory=list)
    "Allowed course.components[].tag values; empty means unrestricted"
    room_attributes: list[RoomAttributeDef] = Field(default_factory=list)
    "Allowed room.features keys with types; empty means any key is allowed"

    @model_validator(mode="after")
    def main_references_exist(self) -> Self:
        if not any(period.id == self.main_period for period in self.periods):
            raise ValueError(f"main_period {self.main_period!r} is not in periods")
        if not any(time_grid.id == self.main_time_grid for time_grid in self.time_grids):
            raise ValueError(f"main_time_grid {self.main_time_grid!r} is not in time_grids")
        return self

    def period(self, period_id: str) -> TermPeriod | None:
        return next((period for period in self.periods if period.id == period_id), None)

    def time_grid(self, time_grid_id: str) -> TermTimeGrid | None:
        return next((time_grid for time_grid in self.time_grids if time_grid.id == time_grid_id), None)

    @property
    def semester(self) -> DateRange:
        """Dates of the main period."""
        period = self.period(self.main_period)
        assert period is not None, "checked by main_references_exist"
        return TermConfig.DateRange(start_date=period.start_date, end_date=period.end_date)

    @property
    def main_grid(self) -> TermTimeGrid:
        time_grid = self.time_grid(self.main_time_grid)
        assert time_grid is not None, "checked by main_references_exist"
        return time_grid

    @property
    def teaching_days(self) -> list[Weekday]:
        """Weekdays on which any time grid teaches, in week order."""
        days = {day for time_grid in self.time_grids for day in time_grid.days}
        return [day for day in Weekday if day in days]


class TermPartialUpdate(SettingBaseModel):
    name: str | None = None
    periods: list[TermPeriod] | None = None
    main_period: str | None = None
    time_grids: list[TermTimeGrid] | None = None
    main_time_grid: str | None = None
    starting_day: Weekday | None = None
    sections: list[SectionConfig] | None = None
    instructor_positions: list[str] | None = None
    course_instructor_roles: list[str] | None = None
    course_component_tags: list[str] | None = None
    room_attributes: list[RoomAttributeDef] | None = None


class TermResourceConfig(SettingBaseModel):
    term: TermConfig
    "Term-level configuration"


class RoomConfig(SettingBaseModel):
    class Room(SettingBaseModel):
        id: str
        "Room identifier used in schedule output"
        name: str
        "Human-readable room name"
        capacity: int | None = None
        "Maximum room capacity"
        features: dict[str, bool | str | int | list[str]] = Field(default_factory=dict)
        "Room attribute values keyed by term.room_attributes[].key"

    rooms: list[Room] = Field(default_factory=list)
    "Available rooms"


class InstructorConfig(SettingBaseModel):
    class Instructor(SettingBaseModel):
        id: str
        "Instructor unique identifier"
        name_en: str | None = None
        "Full English display name, usually given name then family name (e.g. Alex Kim). Preserve preferred order."
        name_ru: str | None = None
        "Full Russian display name, usually family name, given name and optional patronymic (e.g. Ким Алексей Иванович)."
        email: str | None = None
        "Work email when known"
        alias: str | None = None
        "Short handle or Telegram-style alias from staff roster"
        position: str | None = None
        "Staff position from roster (for example, Full Professor, Visiting)"
        slot_preferences: list[InstructorSlotPreferenceEntry] = Field(default_factory=list)
        "Sparse weekday+slot preference grid; omitted cells are neutral"

    instructors: list[Instructor] = Field(default_factory=list)
    "Available instructors"


class InstructorMeetingsCountsResponse(SettingBaseModel):
    counts: dict[str, int]
    "Map of instructor id → placed meetings in the current term"


class SectionConfig(SettingBaseModel):
    class SectionProgram(SettingBaseModel):
        class ProgramTrack(SettingBaseModel):
            code: str
            "Track identifier"
            name: str
            "Track display name"
            groups: list[str] = []
            "Track groups as plain group codes"

        code: str
        "Program identifier"
        name: str
        "Program display name"
        tracks: list[ProgramTrack] = []
        "Program tracks (optional wrapper when groups are split by track)"
        groups: list[str] = []
        "Program-level groups when tracks are not used (for example, elective bucket ids)"
        period: str | None = None
        "Id of term.periods with this program's teaching dates; null uses term.main_period"
        time_grid: str | None = None
        "Id of term.time_grids with this program's teaching days and slots; null uses term.main_time_grid"

    code: str
    "Section identifier"
    name: str
    "English section display name"
    name_ru: str | None = None
    "Russian section display name"
    default_layout: Literal["groups", "compact_groups", "calendar"] | None = None
    "Default timetable layout when opening this section (groups, compact groups, or calendar)"
    programs: list[SectionProgram] = []
    "Programs inside the section"


class StudentsGroups(SettingBaseModel):
    code: str
    "Student entity code (group/program/selector id)"
    name: str | None = None
    "Optional display name"
    estimated_size: int | None = None
    "Expected student count"
    students: list[str] = []
    "Optional explicit student membership list"


type CommonCourseClassTags = Literal["lec", "tut", "lab", "class"]


class WeeklyPatternSlotEdit(SettingBaseModel):
    """Override or cancel one weekly pattern occurrence in a selected week."""

    select_week: dtm.date
    "Date (YYYY-MM-DD) identifying the week (any day in that week)"
    cancel: bool = False
    "If true, skip this meeting for the selected week"
    date: dtm.date | None = None
    "Optional concrete meeting date; defaults to ``weekday`` in that week"
    start_time: dtm.time | None = None
    "Optional meeting start; defaults to the pattern start_time"
    end_time: dtm.time | None = None
    "Optional meeting end; defaults to the pattern end_time"
    room: str | None = None
    "Optional room id; defaults to the pattern room"
    instructor: str | list[str] | None = None
    "Optional instructor id(s); defaults to the pattern instructor"


class WeeklyAlternation(SettingBaseModel):
    """An active week and every second week in both directions, not a start date."""

    anchor_week: dtm.date
    "Date identifying an active week, normalized using term.starting_day"


class WeeklyPatternSlot(SettingBaseModel):
    """Fixed weekly day/time for one meeting in a recurring core-course component."""

    weekday: Weekday
    "Weekday name (for example, MONDAY)"
    start_time: dtm.time
    "Meeting start time"
    end_time: dtm.time
    "Meeting end time"
    room: str | None = None
    "Room id from spreadsheet (for example, 460 or ONLINE)"
    instructor: str | list[str] | None = None
    "Instructor id, or list of ids for co-teaching"
    alternation: WeeklyAlternation | None = None
    "None means weekly; otherwise every two weeks in the anchor phase for the whole semester"
    edits: list[WeeklyPatternSlotEdit] | None = None
    "Per-week overrides or cancellations keyed by ``select_week``"


class SessionOccurrence(SettingBaseModel):
    """One concrete placed meeting (date, time, room, instructor)."""

    date: dtm.date
    "Meeting date (YYYY-MM-DD)"
    start_time: dtm.time
    "Meeting start time"
    end_time: dtm.time
    "Meeting end time"
    room: str | None = None
    "Room id (None or empty if unknown)"
    instructor: str | list[str] | None = None
    "Instructor id(s) for this meeting"


class PeriodRef(SettingBaseModel):
    """Teaching window equal to the current dates of a term period."""

    period: str
    "Term period id"


type SessionActiveWindow = TermConfig.DateRange | PeriodRef


class ComponentSessionSeries(SettingBaseModel):
    """Placed meeting series for a component (electives use calendar dates)."""

    audience: list[str] = []
    "Student group ids for this session series (subset of component audience)"
    active: SessionActiveWindow | None = None
    "Explicit inclusive dates or a term period; null uses the periods of the audience programs"
    weekly_pattern: list[WeeklyPatternSlot] | None = None
    "Fixed weekly slots for core courses"
    dates_pattern: list[SessionOccurrence] | None = None
    "Concrete placed meetings (for electives and other calendar-date series)"


class CourseConfig(SettingBaseModel):
    class Component(SettingBaseModel):
        tag: CommonCourseClassTags | str
        "Class tag (for example, lec, tut, lab, class)"
        per_week: int | None = None
        "Expected configured weekly slots in concurrent teaching weeks; alternation and one-off cancellations do not change this target"
        per_semester: int | None = None
        "Total meetings across the semester (for electives and other non-weekly patterns)"
        instructor_pool: list[str | list[str]] = []
        """
        Candidate instructors; nested list means co-teaching set

        Example:
        - [nikolay_kudasov] # only nikolay_kudasov can teach this class
        - [nikolay_kudasov, anatoliy_baskakov] # any of them can teach this class
        - [[nikolay_kudasov, anatoliy_baskakov], [alexey_stepanov]] # any of them can teach this class, either nikolay_kudasov with anatoliy_baskakov co-teaching, or alexey_stepanov teaching alone
        """
        audience: list[str] = []
        """
        Who attends: each entry is a group id or an ``@`` selector from ``sections`` hierarchy (union if several).

        Examples:
        - ``[@BS_Y1_EN]`` — whole program
        - ``[@MS_Y1/AIDE]`` — one track
        - ``[@BS_Y2_EN/Software Development, @BS_Y2_EN/Cybersecurity]`` — union of tracks
        - ``[ENG-eap1]`` or ``[B22-CBS-02]`` — direct group id
        """
        expected_enrollment: int | None = None
        "Expected enrollment used for room sizing, defer from sum(student_group.size for groups in audience) if None"
        per_group: bool = False
        "Whether one class instance should be created per group, if True, then one class instance will be created for each group in audience. It is useful for lab classes where each group needs a separate meeting. If false, then one class instance (meeting) will be created for all groups in audience, so they will be effectively in same time, same room, same instructor."
        relates_to: int | list[int] | None = None
        "Optional component index or list of indices that this component depends on for same-day/order/back-to-back preferences."
        sessions: list[ComponentSessionSeries] | None = None
        "Concrete placed sessions when known (for example, summer electives from spreadsheet dates)"

    class CourseInstructor(SettingBaseModel):
        id: str
        "Instructor id from the global instructors list"
        role: str
        "Subject role (for example, Primary Instructor, Secondary Instructor, Teaching Assistant)"

    name: str
    "Course name"
    color: str | None = None
    "Optional display color in #RRGGBB format"
    section_code: str
    "Exactly one timetable section this course belongs to (term.sections[].code)"
    short_name: str | None = None
    "Short English display name"
    name_ru: str | None = None
    "Russian display name"
    short_name_ru: str | None = None
    "Short Russian display name"
    notes: str = ""
    "Public notes shown on every meeting of the course"
    moodle_url: str | None = None
    "Optional Moodle course URL"
    instructors: list[CourseInstructor] = Field(default_factory=list)
    "Subject-level staff with roles; preferred in event instructor pickers"
    components: list[Component]
    "Course subparts (lec/tut/lab/…) to schedule"

    @field_validator("color")
    @classmethod
    def normalize_color(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.upper()
        if not re.fullmatch(r"#[0-9A-F]{6}", normalized):
            raise ValueError("color must match #RRGGBB")
        return normalized


class SectionsConfig(SettingBaseModel):
    sections: list[SectionConfig] = Field(default_factory=list)
    "Section-based hierarchy from dtsn.yaml"
    students_groups: list[StudentsGroups] = Field(default_factory=list)
    "Student groups entries"


class CoursesConfig(SettingBaseModel):
    courses: list[CourseConfig] = Field(default_factory=list)
    "All courses to schedule"


class ScheduleConfigUpdate(SettingBaseModel):
    term: TermPartialUpdate | None = None
    "Term-level configuration (sections are nested inside term)"
    rooms: list[RoomConfig.Room] | None = None
    "Available rooms"
    instructors: list[InstructorConfig.Instructor] | None = None
    "Available instructors"
    students_groups: list[StudentsGroups] | None = None
    "Student groups entries"
    courses: list[CourseConfig] | None = None
    "All courses to schedule"


class ScheduleConfig(SettingBaseModel):
    term: TermConfig
    "Term-level configuration (sections are nested inside term)"
    rooms: list[RoomConfig.Room] = Field(default_factory=list)
    "Available rooms"
    instructors: list[InstructorConfig.Instructor] = Field(default_factory=list)
    "Available instructors"
    students_groups: list[StudentsGroups] = Field(default_factory=list)
    "Student groups entries"
    courses: list[CourseConfig] = Field(default_factory=list)
    "All courses to schedule"

    @classmethod
    def from_yaml(cls, path: Path) -> Self:
        with open(path, encoding="utf-8") as f:
            yaml_config = yaml.safe_load(f)
        return cls.model_validate(yaml_config)

    @classmethod
    def save_schema(cls, path: Path) -> None:
        with open(path, "w", encoding="utf-8") as f:
            schema = {
                "$schema": "https://json-schema.org/draft-07/schema",
                **cls.model_json_schema(),
            }
            yaml.dump(schema, f, sort_keys=False)

    @classmethod
    def openapi_schema(cls) -> dict:
        ref = "#/components/schemas/{model}"
        root = cls.model_json_schema(ref_template=ref)
        defs = root.pop("$defs", {})
        schemas = {**defs, cls.__name__: root}
        return {
            "openapi": "3.1.0",
            "info": {
                "title": "Schedule Assistant Config",
                "version": "0.1.0",
                "description": "OpenAPI schema for schedule-assistant YAML configuration files.",
            },
            "components": {"schemas": schemas},
        }

    @classmethod
    def save_openapi_schema(cls, path: Path) -> None:
        with open(path, "w", encoding="utf-8") as f:
            yaml.dump(cls.openapi_schema(), f, sort_keys=False)


TermConfig.model_rebuild()
TermPartialUpdate.model_rebuild()
ScheduleConfig.model_rebuild()
