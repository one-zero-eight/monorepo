import datetime as dtm
from enum import StrEnum
from typing import Any

from pydantic import Field, computed_field

from src.schedule_assistant.schema_base import ScheduleAssistantSchema


class ConflictMode(StrEnum):
    SKIP = "skip"
    BOOK = "book"
    SPLIT = "split"


class ReviewKind(StrEnum):
    READY = "ready"
    UPDATE = "update"
    BOOKED = "booked"
    CONFLICT = "conflict"
    PENDING_APPROVAL = "pending_approval"
    UNKNOWN = "unknown"
    DECLINED = "declined"


class ConflictHit(ScheduleAssistantSchema):
    start: dtm.datetime
    "Occurrence start that overlaps an existing booking"
    end: dtm.datetime
    "Occurrence end that overlaps an existing booking"
    title: str
    "Title of the overlapping Outlook booking"
    room_id: str
    "Room of the overlapping booking"


class ReviewSlot(ScheduleAssistantSchema):
    slot_id: str
    "Stable id for this bookable slot"
    label: str
    "Human-readable schedule line"
    date: str
    "ISO date for a one-off slot, or weekday name for a weekly series"
    start_time: str
    "Slot start time HH:MM:SS"
    end_time: str
    "Slot end time HH:MM:SS"
    room: str | None = None
    "Room id to book, if any"
    bookable: bool
    "False when the room is missing, online, or unknown"
    disabled_reason: str | None = None
    "Why the slot cannot be booked"
    recurring: bool = False
    "True for weekly series payloads"
    review_kind: ReviewKind | None = None
    "Classification against current Outlook bookings"
    partially_booked: bool = False
    "True when this slot already has a matching auto-booking"
    can_split: bool = False
    "True when a weekly conflict can be booked around conflicting dates"
    conflicts: list[ConflictHit] = Field(default_factory=list)
    "Overlapping foreign Outlook bookings"
    room_response: str = "Unknown"
    "The room's answer to the matching Auto bookings, when they agree"
    booking_ids: list[str] = Field(default_factory=list)
    "BMP booking ids of the matching Auto bookings"
    recurrence_start: str | None = None
    recurrence_end: str | None = None
    occurrence_dates: list[str] = Field(default_factory=list)
    covered_dates: list[str] = Field(default_factory=list)
    missing_dates: list[str] = Field(default_factory=list)
    can_cancel: bool = False


class ReviewComponent(ScheduleAssistantSchema):
    component_id: str
    "Stable id for the course component + audience session"
    label: str
    "Component tag and audiences"
    slots: list[ReviewSlot]


class ReviewCourse(ScheduleAssistantSchema):
    course_id: str
    "Course name"
    name: str
    "Course display name"
    components: list[ReviewComponent]


class ReviewProgram(ScheduleAssistantSchema):
    program_id: str
    "Program track label"
    name: str
    "Program track label"
    courses: list[ReviewCourse]


class ExtraAutoBooking(ScheduleAssistantSchema):
    extra_id: str
    "Stable id of this extra booking in the review"
    label: str
    "Human-readable extra booking line"
    room_id: str
    start: dtm.datetime
    "Booking start"
    end: dtm.datetime
    "Booking end"
    title: str
    "Outlook title"
    outlook_booking_id: str | None = None
    "BMP booking id when we can manage the booking"
    room_response: str | None = None
    can_cancel: bool = False
    "True only if the booking is fully known and has no matching teaching dates"


class BookingUpdate(ScheduleAssistantSchema):
    update_id: str
    slot_id: str
    title: str
    before: str
    after: str


class BookingReview(ScheduleAssistantSchema):
    programs: list[ReviewProgram]
    extra_auto_bookings: list[ExtraAutoBooking] = Field(default_factory=list)
    updates: list[BookingUpdate] = Field(default_factory=list)
    invitations: list[BookingUpdate] = Field(default_factory=list)


class BookJobRequest(ScheduleAssistantSchema):
    slot_ids: list[str]
    "Selected slot ids from the review tree"
    conflict_modes: dict[str, ConflictMode] = Field(default_factory=dict)
    "Per-slot action for conflict rows: skip, book, or split"


class CancelJobRequest(ScheduleAssistantSchema):
    extra_ids: list[str] = Field(min_length=1)
    "Extra Auto bookings to cancel, whole series"


class UpdateJobRequest(ScheduleAssistantSchema):
    update_ids: list[str] = Field(min_length=1)
    "Changes selected from the current booking review"


class JobKind(StrEnum):
    BOOK = "book"
    CANCEL = "cancel"
    UPDATE = "update"


class JobStatus(StrEnum):
    RUNNING = "running"
    "Sending, or waiting for the pause that Exchange asked for"
    DONE = "done"
    STOPPED = "stopped"
    "The operator stopped it; queued bookings were not sent"
    FAILED = "failed"
    "The job itself broke; see error"


class JobItemState(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    "Sent to room-booking; the answer has not come back yet"
    BOOKED = "booked"
    "Booked in Outlook. The room answers minutes later; its answer is in the booking review"
    CANCELLED = "cancelled"
    "Cancelled in Outlook; see `release` for the room"
    UPDATED = "updated"
    "The existing organizer meeting was updated in Outlook; see `release` for the vacated room times"
    SKIPPED = "skipped"
    "Not sent because the job was stopped"
    ERROR = "error"


class RoomAnswer(StrEnum):
    WAITING = "waiting"
    "The room has not answered yet"
    ACCEPTED = "accepted"
    PENDING_APPROVAL = "pending_approval"
    "The room answered Tentative: a person still has to approve it"
    DECLINED = "declined"
    NO_ANSWER = "no_answer"
    "No answer long after the job ended"


class ReleaseState(StrEnum):
    PENDING = "pending"
    "Not checked yet, or the room still shows a vacated time as busy"
    RELEASED = "released"
    "Every vacated time is free in the room's availability"
    HELD = "held"
    "Still busy long after the change: Exchange did not apply it to the room calendar"


class RoomWindow(ScheduleAssistantSchema):
    room_id: str
    start: dtm.datetime
    end: dtm.datetime


class BookingJobItem(ScheduleAssistantSchema):
    index: int
    title: str
    "What is booked or cancelled, as the operator sees it"
    room_id: str | None
    start: dtm.datetime | None
    end: dtm.datetime | None
    recurring: bool = False
    state: JobItemState = JobItemState.QUEUED
    booking_id: str | None = None
    "BMP booking id once booked, or the booking being cancelled"
    error: str | None = None
    sent_at: dtm.datetime | None = None
    updated_at: dtm.datetime | None = None
    request: dict[str, Any] = Field(default_factory=dict)
    "Book jobs: the create request sent to room-booking, with its operation id"
    answer: RoomAnswer | None = None
    "The room's answer to a created or updated booking; None when there is nothing to answer"
    answer_checked_at: dtm.datetime | None = None
    vacated: list[RoomWindow] = Field(default_factory=list)
    "Future room times that this update or cancellation frees"
    release: ReleaseState | None = None
    "Whether the rooms are free at the vacated times; None when nothing is vacated or it was not sent"
    held: list[RoomWindow] = Field(default_factory=list)
    "Vacated times still busy at the last check"
    release_checked_at: dtm.datetime | None = None


class BookingJob(ScheduleAssistantSchema):
    job_id: str
    kind: JobKind
    status: JobStatus
    stop_requested: bool
    "Stop was pressed; the job ends after the request in progress"
    created_by: str | None = None
    created_at: dtm.datetime
    updated_at: dtm.datetime
    finished_at: dtm.datetime | None = None
    error: str | None = None
    paused_until: dtm.datetime | None = None
    "Exchange asked to pause; sending resumes at this time"
    items: list[BookingJobItem]

    @computed_field
    @property
    def counts(self) -> dict[JobItemState, int]:
        "Number of items in each state; every state is present"
        return {state: sum(item.state == state for item in self.items) for state in JobItemState}

    @computed_field
    @property
    def total(self) -> int:
        return len(self.items)
