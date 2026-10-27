import datetime as dtm
import re
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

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


class TermBlock(SettingBaseModel):
    id: str
    "Stable block identifier referenced by session series"
    name: str
    "Human-readable teaching block name"
    start_date: dtm.date
    "Inclusive block start date"
    end_date: dtm.date
    "Inclusive block end date"


class TermConfig(SettingBaseModel):
    class DateRange(SettingBaseModel):
        start_date: dtm.date
        "Inclusive range start date in ISO format (YYYY-MM-DD)"
        end_date: dtm.date
        "Inclusive range end date in ISO format (YYYY-MM-DD)"

    name: str
    "Academic term name (for example, Fall 2025)"
    semester: DateRange
    "Single teaching period (start and end dates inclusive)"
    blocks: list[TermBlock] = Field(default_factory=list)
    "Named inclusive teaching windows resolved live by session block_id"
    days: list[Weekday] = [
        Weekday.MONDAY,
        Weekday.TUESDAY,
        Weekday.WEDNESDAY,
        Weekday.THURSDAY,
        Weekday.FRIDAY,
        Weekday.SATURDAY,
    ]
    "Working days used by the scheduler (for example, MONDAY..SATURDAY)"
    starting_day: Weekday = Weekday.MONDAY
    "Starting day of the week (for example, MONDAY)"
    time_slots: list[TermTimeSlot] = [
        TermTimeSlot(start_time=dtm.time(9, 0), end_time=dtm.time(10, 30)),
        TermTimeSlot(start_time=dtm.time(10, 40), end_time=dtm.time(12, 10)),
        TermTimeSlot(start_time=dtm.time(12, 40), end_time=dtm.time(14, 10)),
        TermTimeSlot(start_time=dtm.time(14, 20), end_time=dtm.time(15, 50)),
        TermTimeSlot(start_time=dtm.time(16, 0), end_time=dtm.time(17, 30)),
        TermTimeSlot(start_time=dtm.time(17, 40), end_time=dtm.time(19, 10)),
        TermTimeSlot(start_time=dtm.time(19, 20), end_time=dtm.time(20, 50)),
    ]
    "Teaching slots for the term"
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


class TermPartialUpdate(SettingBaseModel):
    name: str | None = None
    semester: TermConfig.DateRange | None = None
    blocks: list[TermBlock] | None = None
    days: list[Weekday] | None = None
    starting_day: Weekday | None = None
    time_slots: list[TermTimeSlot] | None = None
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
        "English display name"
        name_ru: str | None = None
        "Russian display name"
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
        time_slots: list[TermTimeSlot] | None = None
        "Optional custom teaching slots for this program; when set, replaces term.time_slots for this program"
        semester: TermConfig.DateRange | None = None
        "Optional teaching window for this program; when set, replaces term.semester for this program"

    code: str
    "Section identifier"
    name: str
    "Section display name"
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
    notes: str | None = None
    "Public notes: None inherits course notes; an empty string suppresses them"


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
    notes: str | None = None
    "Public notes: None inherits course notes; an empty string suppresses them"


class ComponentSessionSeries(SettingBaseModel):
    """Placed meeting series for a component (electives use calendar dates)."""

    audience: list[str] = []
    "Student group ids for this session series (subset of component audience)"
    block_id: str | None = None
    "Term block whose current dates define the teaching window; mutually exclusive with active"
    active: TermConfig.DateRange | None = None
    "Custom inclusive teaching window for series without block_id; null uses the audience semester"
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
    "Public notes inherited by meetings without their own override"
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
