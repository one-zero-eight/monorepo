from enum import StrEnum
from typing import Annotated

from pydantic import Field

from src.schedule_assistant.modules.schedule_config.schemas import SettingBaseModel, TermConfig
from src.schedule_assistant.schema_base import ScheduleAssistantSchema

TERM_ID_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"


class TermStatus(StrEnum):
    HIDDEN = "hidden"
    "Only moderators see the term"
    PRELIMINARY = "preliminary"
    "Everyone sees the term; the timetable is marked as preliminary and may change"
    PUBLISHED = "published"
    "Everyone sees the final timetable"


VISIBLE_TERM_STATUSES = (TermStatus.PRELIMINARY, TermStatus.PUBLISHED)


class TermSummary(ScheduleAssistantSchema):
    id: str
    "Stable term identifier used in URLs (for example, fall-2026)"
    name: str
    "Academic term name (for example, Fall 2026)"
    status: TermStatus
    "Who sees the term and whether its timetable is final"
    semester: TermConfig.DateRange
    "Dates of the main period"
    teaching_window: TermConfig.DateRange
    "Bounding window of all term periods; a term is running while today is inside it"


class TermCreate(SettingBaseModel):
    id: Annotated[str, Field(pattern=TERM_ID_PATTERN)]
    "Stable term identifier used in URLs: lowercase letters, digits and single hyphens (for example, fall-2026)"
    name: str
    "Academic term name (for example, Fall 2026)"
    semester: TermConfig.DateRange
    "Dates of the main period"
    status: TermStatus = TermStatus.HIDDEN
    "Initial status"
    copy_from: str | None = None
    """
    Term id to copy settings, time grids, rooms, instructors and student groups from.

    Periods are not copied because their dates belong to the source term: the copy gets one main period with
    `semester` dates, and its programs study in it until they get their own period. Courses are not copied.
    """


class TermStatusUpdate(SettingBaseModel):
    status: TermStatus
    "New status"
