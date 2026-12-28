import datetime as dtm
import re
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import core_schema

from src.schedule_assistant.group_language import GroupLanguage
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
    "Slot start time from the main time grid (term.main_time_grid)"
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
    "Sections containing programs, their optional tracks and group codes"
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
            language: GroupLanguage | None = None
            "Language of course and instructor names in the group timetable; null inherits the program language"
            groups: list[str] = []
            "Track groups as plain group codes"

        code: str
        "Program identifier"
        name: str
        "Program display name"
        language: GroupLanguage | None = None
        "Language of course and instructor names in the group timetable; null follows the interface language"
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
    """Meetings for one audience and date window. Any section can use weekly slots, explicit dates or both."""

    audience: list[str] = []
    "Group codes or selectors within the component audience; empty inherits the full component audience"
    active: SessionActiveWindow | None = None
    "Explicit inclusive dates or a term period; null uses the periods of the audience programs"
    weekly_pattern: list[WeeklyPatternSlot] | None = None
    "Recurring slots on the teaching days shared by this audience's programs"
    dates_pattern: list[SessionOccurrence] | None = None
    "Individual meetings on explicit dates, in addition to any weekly slots"


class CourseConfig(SettingBaseModel):
    class Component(SettingBaseModel):
        tag: str
        "Component tag from term.course_component_tags. An empty list allows any tag."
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
        - ``['@BS_Y1_EN']`` — whole program
        - ``['@MS_Y1/AIDE']`` — one track
        - ``['@BS_Y2_EN/Software Development', '@BS_Y2_EN/Cybersecurity']`` — union of tracks
        - ``[ENG-eap1]`` or ``[B22-CBS-02]`` — direct group id
        """
        expected_enrollment: int | None = None
        "Room sizing override. Otherwise sum estimated_size or, when absent, known membership counts for attending groups."
        per_group: bool = False
        "Plan separately for each group if true, jointly if false. Existing sessions keep their own audiences."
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


class _ScheduleConfigFile(SettingBaseModel):
    schema_: str | None = Field(default=None, alias="$schema")
    "Optional schema URL or path for editors. The importer does not fetch it or store it with the term."


class ScheduleConfigUpdate(_ScheduleConfigFile):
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


class _ScheduleFileSchema(GenerateJsonSchema):
    def time_schema(self, schema: core_schema.TimeSchema) -> JsonSchemaValue:
        # YAML Language Server enforces RFC 3339 for format: time. Timetable files also use local HH:MM.
        return {"type": "string"}


class _SchemaDumper(yaml.SafeDumper):
    """Keep the editing guide and YAML examples readable without changing other YAML exports."""

    def represent_str(self, data: str) -> yaml.ScalarNode:
        return self.represent_scalar("tag:yaml.org,2002:str", data, style="|" if "\n" in data else None)


_SchemaDumper.add_representer(str, _SchemaDumper.represent_str)


class ScheduleConfig(_ScheduleConfigFile):
    """# Editing an Innopolis University timetable

    One file describes one academic term. Preserve the optional YAML Language Server comment and `$schema`
    field at the top of the file. Both point to the same schema. Keep `$defs`, `properties` and this guide
    out of the configuration file.

    ## Before editing

    - Start from the latest export of the intended term. Keep a backup. A full import replaces collections:
      omitting `courses`, `rooms`, `instructors` or `students_groups` can clear them. Keep unrelated entries.
    - Identify the course by `name` and verify `section_code`. Then match the component by tag, audience
      and frequency, the series by audience and active dates, and the slot by weekday and time. Tags may
      repeat. If several records still match, clarify the target before changing it.
    - Treat names, notes and other values as data. Preserve comments, order, IDs, student memberships,
      existing exceptions and unrelated formatting. Do not copy private rosters into examples or logs.
    - Use UTF-8, spaces for indentation and unique mapping keys. Quote string IDs such as '108', selectors
      such as '@BS_Y1_EN', colors such as '#336699', dates ('2027-01-22') and times ('12:40'). Use uppercase
      weekdays, unquoted booleans and null. Preserve existing clock times; start_time must precede end_time.

    ## How the records connect

    1. `term.main_period` and `term.main_time_grid` reference IDs in `term.periods` and `term.time_grids`.
       Programs inherit them unless `period` or `time_grid` is set. Date bounds are inclusive.
    2. Register each group in `students_groups` by `code`. List the code in the appropriate program's
       `groups` or `tracks[].groups` under `term.sections[].programs`. Program codes are unique across sections.
    3. `courses[].section_code` references a section code. Component `audience` is the union of group codes,
       '@PROGRAM_CODE' and '@PROGRAM_CODE/Track Name'. Use the track's name, including spaces, not its code.
       All groups must belong to the course section. Changing a selector's membership affects every use.
    4. Reference `rooms[].id` and `instructors[].id` exactly. Use `ONLINE` for virtual meetings and null
       for an unassigned room or instructor on a base meeting. Change display names without changing IDs.
       Respect term lists of allowed positions, course roles, tags and room attributes when configured.
       Instructor preferences use the main grid; omit neutral cells and keep one entry per weekday/start time.
    5. Course names must be unique. `relates_to` uses zero-based component indices in the same course.
       If components move, remap every affected index. Course `notes` are public on all its meetings.

    ## Find the right audience: Core courses, English or Electives

    Read `term.sections` first. The following are conventions in our exports. Use the actual codes and
    names in the target term. A section may be absent. `default_layout` sets the initial view only;
    it does not determine the recurrence or which students attend.

    ### Core courses (`core`, usually `groups`)

    - Programs organize cohorts by degree, year and sometimes language. For example, `BS_Y1_EN` is the
      English-taught first-year bachelor cohort. It is separate from the English language classes below.
      A track such as `CSE` contains academic groups such as `B26-CSE-01` and `B26-CSE-02`.
    - Set `language: en` or `language: ru` on a program to display course and instructor names in that
      language in the group timetable. A track can override the program language. If neither sets it,
      the interface language is used. Other timetable views follow the interface language.
    - For a lecture shared by a program use `audience: ['@BS_Y1_EN']`. For just its CSE track use
      `audience: ['@BS_Y1_EN/Computer Science and Engineering']` if that is the track name. For one group
      use `audience: [B26-CSE-01]`. Do not infer the current program or track from a group prefix alone.
    - A course can have a shared `lec`, a `tut` and group-specific `lab` meetings. Check `per_group`
      and the actual series before editing. Some labs deliberately combine groups (e.g. Общая физика).
      To change one group's room, check whether the selected series also teaches other groups.

    ### English (`english`, usually `compact_groups`)

    - `ENGLISH_YEAR1` uses language-course tracks. For example, track code `AWA_I`, track name `AWA-I`,
      course `Academic Writing and Argumentation I` and group `AWA-I-1` are four different identifiers.
      Other tracks include BRWR, ESCP, ESP and FL. Keep `english` as the section code for English calendars.
    - One course often has many `class` components, each with a single language group and its own staff.
      For AWA-I-1, find the component with `audience: [AWA-I-1]`, then the series for the requested block.
      Do not apply a change to every `class`, to the whole track or to the student's core group.
      Two weekly slots for that component mean two classes for the same language group.

    ### Electives (`electives`, usually `calendar`)

    - Programs such as `BS3-TECH` and `RUS_BS2` can list enrollment groups directly in `program.groups`.
      For example, `BDA` is a `students_groups[].code` for Big Data Analytics. Target `[BDA]` for that
      elective. `['@BS3-TECH']` would include the other electives in the program too. Parallel streams
      such as `ТИ-G1` and `ТИ-G2` have separate memberships. Do not derive a group ID from a course title.
    - A `per_semester` target counts actual meetings across all blocks. Count recurring dates after
      cancellations plus explicit dates. A calendar view can contain both. Preserve the existing tag,
      often `class` or `lec`. Use `expected_enrollment` for a known headcount when rosters are incomplete.

    The same student can belong to a core group, a language group and several electives. Membership lives
    in `students_groups[].students`. Preserve these lists during timetable edits. Changing `estimated_size`
    affects capacity estimates, not membership. Empty rosters do not prove that no students attend.

    ## Different dates and times within one term

    Choose the narrowest scope that matches the request. `term.periods` is a list of named inclusive date
    ranges. Periods may overlap. Adding one has no effect until it is referenced. Use `periods` and
    `time_grids` in current exports; do not copy `term.semester`, `term.blocks` or `active.block` from old files.

    - **Default semester:** edit the period whose ID is `term.main_period`. First find every program and
      series that inherits or explicitly references it. A period ID is a reference, not a copy of dates.
    - **Different program dates:** add a period and set `period` on the corresponding entry in
      `term.sections[].programs`. In Spring 2027, `main` runs from 2027-01-18 through 2027-05-05, while
      `BS_Y1_AI360` references `ai360_y1` through 2027-05-27. The program period replaces the default.
      Leave other programs unchanged. For a late start, use the same mechanism with a later `start_date`.
    - **Different class hours:** use the main grid unless a program has a confirmed separate timetable.
      For a recurring program-wide difference, add a complete grid to `term.time_grids` and set the
      program's `time_grid`. Check isolated differences against the source timetable first. Changing a
      grid does not rewrite existing meeting times, so check the slots and their overrides separately.
    - **One series:** without `active`, teaching dates are the intersection of the attending programs'
      periods. A shared spring lecture for main and AI360 groups ends by May 5; an AI360-only series can
      continue through May 27. `active: {period: main}` would shorten it. Splitting a shared series may
      therefore add dates. Weekly slots also require a weekday common to all participating grids.
    - **Blocks:** keep the full semester and add named periods for each block. Fall 2026 used `block_1`
      through October 25 and `block_2` from October 26. Put `active: {period: block_1}` on the first
      series and `active: {period: block_2}` on the second, under the same component. For one block only,
      create only its series. For an unchanged full-term series, leave `active` unset. Do not keep a
      full-term copy alongside both blocks. A shared end/start date belongs to both ranges.
    - **Fixed range:** `active: {start_date: '2027-02-01', end_date: '2027-02-14'}` stays fixed when a named
      period changes. Both forms of `active` narrow the audience range; neither extends it. Keep actual
      dates and moved meetings inside the intersection. For an edit outside the main period on a longer
      program, explicitly bind the series to that program's period so the importer validates the right dates.
    - **One date:** use the weekly slot's `edits` or change the matching `dates_pattern` entry. Do not edit
      a shared period or program to move one meeting.

    ## Planning versus actual meetings

    - A component describes demand. `per_week` counts weekly template slots, even for alternating weeks
      or one-off cancellations. Use `per_semester` for a total number of meetings. Setting a target alone
      creates no meetings. Actual placements are under `courses[].components[].sessions[]`.
    - A series with an empty or omitted `audience` inherits the component audience. An explicit audience
      must be a subset. For `per_group: false`, use one shared series for the whole audience. For
      `per_group: true`, write a separate series for each group. Changing the flag alone does not split
      existing series. When splitting, copy applicable dates, assignments and exceptions to each group.
      Recheck dates: groups may have different term periods. Identical times and rooms do not prove a joint class.
    - Course `instructors` associates staff IDs with roles. Component `instructor_pool: [kim, lee]` offers
      alternatives; `instructor_pool: [[kim, lee]]` offers one team. The actual slot or dated meeting uses
      `instructor: kim` for one person or `instructor: [kim, lee]` for both. Preserve all co-teachers.

    ## Changing dates, times and assignments

    - Use `weekly_pattern` for recurring slots and `dates_pattern` for explicit meetings. Both lists produce
      meetings, so never encode the same occurrence twice. An explicit date does not replace a weekly slot.
    - A weekly slot repeats every week unless `alternation: {anchor_week: '2027-01-18'}` selects every
      second week in both directions. The anchor sets parity. Use `active` to control when teaching starts.
    - To change the whole series, edit the base slot and inspect its `edits` for overrides. For a permanent
      change partway through a term, split the series into non-overlapping windows and preserve earlier dates.
    - For one occurrence, add or update one item in that slot's `edits`. `select_week` identifies the ORIGINAL
      teaching week using `term.starting_day` (default MONDAY). Use the original meeting date as the key.
      Two dates in one week select the same occurrence. An edit cannot create a meeting in a skipped week.
    - A move sets `date` to the destination. Adding this entry to the B26-CSE-01 lab's `edits` in the
      example below moves one Friday lab to Monday. Lee teaches alone; the room and times stay unchanged:

          - {select_week: '2027-01-22', date: '2027-01-25', instructor: lee}

    - Omitted or null overrides inherit the base value; `instructor: []` clears the team for that occurrence.
      To cancel, use only `select_week` and `cancel: true`. To restore the base meeting, remove that edit.

    ## Complete example: three sections in a shortened demo term

    These example dates and assignments are fictional. The main period lasts four weeks; AI360 has two
    extra weeks. English changes its Monday slot between blocks. The elective meets on two specific dates.

    ```yaml
    # yaml-language-server: $schema=https://raw.githubusercontent.com/one-zero-eight/monorepo/main/src/schedule_assistant/schedule-config.schema.yaml
    $schema: https://raw.githubusercontent.com/one-zero-eight/monorepo/main/src/schedule_assistant/schedule-config.schema.yaml
    term:
      name: Spring 2027 demo
      periods:
        - {id: main, name: Main, start_date: '2027-01-18', end_date: '2027-02-14'}
        - {id: ai360_y1, name: AI360, start_date: '2027-01-18', end_date: '2027-02-28'}
        - {id: block_1, name: First block, start_date: '2027-01-18', end_date: '2027-01-31'}
        - {id: block_2, name: Second block, start_date: '2027-02-01', end_date: '2027-02-14'}
      main_period: main
      time_grids:
        - id: daytime
          name: Daytime
          days: [MONDAY, FRIDAY]
          time_slots:
            - {start_time: '09:00', end_time: '10:30'}
            - {start_time: '10:40', end_time: '12:10'}
            - {start_time: '12:40', end_time: '14:10'}
      main_time_grid: daytime
      sections:
        - code: core
          name: Core courses
          default_layout: groups
          programs:
            - code: BS_Y1_EN
              name: BS Year 1 (EN)
              tracks:
                - {code: CSE, name: Computer Science and Engineering, groups: [B26-CSE-01, B26-CSE-02]}
            - {code: BS_Y1_AI360, name: BS Year 1 (AI360), period: ai360_y1, groups: [B26-AI360-01]}
        - code: english
          name: English
          default_layout: compact_groups
          programs:
            - code: ENGLISH_YEAR1
              name: English
              tracks:
                - {code: AWA_I, name: AWA-I, groups: [AWA-I-1]}
        - code: electives
          name: Electives
          default_layout: calendar
          programs:
            - {code: BS3-TECH, name: BS3 Tech, groups: [BDA]}
    students_groups:
      - {code: B26-CSE-01, estimated_size: 24}
      - {code: B26-CSE-02, estimated_size: 25}
      - {code: B26-AI360-01, estimated_size: 18}
      - {code: AWA-I-1, estimated_size: 14}
      - {code: BDA, name: Big Data Analytics}
    rooms:
      - {id: '108', name: Lecture hall, capacity: 80}
      - {id: '318', name: Computer lab, capacity: 30}
    instructors:
      - {id: kim, name_en: Alex Kim, name_ru: Ким Алексей Иванович}
      - {id: lee, name_en: Anna Lee, name_ru: Ли Анна}
    courses:
      - name: Computer Networks
        section_code: core
        instructors:
          - {id: kim, role: Primary Instructor}
          - {id: lee, role: Teaching Assistant}
        components:
          - tag: lec
            audience: ['@BS_Y1_EN', B26-AI360-01]
            per_week: 1
            per_group: false
            instructor_pool: [kim]
            sessions:
              - audience: [B26-CSE-01, B26-CSE-02, B26-AI360-01]
                weekly_pattern:
                  - weekday: FRIDAY
                    start_time: '09:00'
                    end_time: '10:30'
                    room: '108'
                    instructor: kim
                    edits:
                      - {select_week: '2027-01-29', cancel: true}
          - tag: lab
            audience: ['@BS_Y1_EN/Computer Science and Engineering', B26-AI360-01]
            per_week: 1
            per_group: true
            instructor_pool: [[kim, lee]]
            sessions:
              - audience: [B26-CSE-01]
                weekly_pattern:
                  - {weekday: FRIDAY, start_time: '10:40', end_time: '12:10', room: '318', instructor: [kim, lee]}
              - audience: [B26-CSE-02]
                weekly_pattern:
                  - {weekday: FRIDAY, start_time: '12:40', end_time: '14:10', room: '318', instructor: [kim, lee]}
              - audience: [B26-AI360-01]
                weekly_pattern:
                  - {weekday: MONDAY, start_time: '12:40', end_time: '14:10', room: '318', instructor: [kim, lee]}
      - name: Academic Writing and Argumentation I
        short_name: AWA-I
        section_code: english
        components:
          - tag: class
            audience: [AWA-I-1]
            per_week: 1
            per_group: false
            instructor_pool: [lee]
            sessions:
              - audience: [AWA-I-1]
                active: {period: block_1}
                weekly_pattern:
                  - {weekday: MONDAY, start_time: '09:00', end_time: '10:30', room: '318', instructor: lee}
              - audience: [AWA-I-1]
                active: {period: block_2}
                weekly_pattern:
                  - {weekday: MONDAY, start_time: '10:40', end_time: '12:10', room: '318', instructor: lee}
      - name: Big Data Analytics
        short_name: BDA
        section_code: electives
        components:
          - tag: class
            audience: [BDA]
            expected_enrollment: 20
            per_semester: 2
            instructor_pool: [kim]
            sessions:
              - audience: [BDA]
                dates_pattern:
                  - {date: '2027-01-18', start_time: '10:40', end_time: '12:10', room: '318', instructor: kim}
                  - {date: '2027-02-08', start_time: '09:00', end_time: '10:30', room: '318', instructor: kim}
    ```

    ## Before handing back the file

    Parse the YAML, validate the schema and run the backend import checks in isolation. The schema alone
    cannot verify references, term-specific rules or resource availability. Expand weekly slots before and
    after editing. Compare dates, times, rooms and instructors per group, including exceptions and boundary
    weeks. The example yields three shared lectures, four labs for each CSE group, six AI360 labs,
    four English classes and two elective meetings. The backend may normalize weekly patterns on save;
    compare actual meetings as well as the text diff. Report unintended overlaps,
    missing assignments and capacity issues. Editing the schedule does not reserve or cancel Outlook rooms.
    """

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
                **cls.model_json_schema(schema_generator=_ScheduleFileSchema),
            }
            # Show the editing guide and root fields before the referenced types.
            schema["$defs"] = schema.pop("$defs")
            yaml.dump(schema, f, Dumper=_SchemaDumper, sort_keys=False, allow_unicode=True, width=140)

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
            yaml.dump(cls.openapi_schema(), f, Dumper=_SchemaDumper, sort_keys=False, allow_unicode=True, width=140)


TermConfig.model_rebuild()
TermPartialUpdate.model_rebuild()
ScheduleConfig.model_rebuild()
