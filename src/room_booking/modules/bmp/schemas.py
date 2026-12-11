import datetime as dtm
from typing import Literal

from pydantic import BaseModel, Field

from src.room_booking.modules.bookings.recurrence import RecurrencePattern
from src.room_booking.modules.bookings.tz_utils import MSKDatetime

type RoomResponse = Literal["Accept", "Tentative", "Decline", "Unknown", "NoResponseReceived", "Organizer"]

OPERATION_ID_PATTERN = r"^[A-Za-z0-9_.:-]+$"


class BmpCreateRequest(BaseModel):
    operation_id: str = Field(min_length=1, max_length=200, pattern=OPERATION_ID_PATTERN)
    "Caller's id of this booking. Sending the same id again returns the existing booking instead of a second one."
    room_id: str
    title: str
    "Title without the `Auto: ` prefix"
    start: MSKDatetime
    end: MSKDatetime
    recurrence: RecurrencePattern | None = None
    categories: list[str] = Field(default_factory=list)
    "Outlook categories; `Auto` is always added"
    participant_emails: list[str] = Field(default_factory=list)
    description: str | None = None
    "Text placed above the standard footer of the meeting body"


class BmpCreated(BaseModel):
    operation_id: str
    booking_id: str | None = None
    "Item id of the meeting in the BMP calendar; None when creating failed"
    uid: str | None = None
    "iCalendar UID, the same in the room's copy"
    existed: bool = False
    "The operation id was already booked; nothing was sent"
    error: str | None = None


class BmpStatus(BaseModel):
    booking_id: str
    exists: bool
    "False once the meeting is cancelled or deleted"
    room_id: str | None = None
    title: str | None = None
    start: MSKDatetime | None = None
    end: MSKDatetime | None = None
    room_response: RoomResponse | None = None
    "The room's answer as recorded on the organizer's meeting"
    error: str | None = None


class BmpPlacement(BaseModel):
    room_id: str
    start: MSKDatetime
    end: MSKDatetime


class BmpExpectedPlacement(BmpPlacement):
    recurrence: str | None = None
    "Current recurrence XML from the organizer listing; null for an individual meeting"
    participant_emails: list[str] | None = None
    "Current invited people, excluding room resources; required when changing invitations"


class BmpUpdateRequest(BmpPlacement):
    booking_id: str
    "Organizer ID of the booking, or of its series when occurrence_start is set"
    expected: BmpExpectedPlacement
    "Refuse to overwrite a booking that has moved since the review"
    occurrence_start: MSKDatetime | None = None
    "Original start of a single occurrence to move in a series"
    recurrence: RecurrencePattern | None = None
    "Desired recurrence for a series update"
    participant_emails: list[str] | None = None
    "Desired invited people; null preserves invitations, an empty list removes them"


class BmpUpdated(BaseModel):
    booking_id: str
    "Organizer ID of the meeting that was updated"
    updated: bool
    "True if Outlook has the requested placement, including when a retry finds it already updated"
    error: str | None = None


class BmpDeleteRequest(BaseModel):
    booking_id: str
    occurrence_start: MSKDatetime | None = None
    "Delete only the occurrence of a series that starts at this time; None deletes the whole meeting or series"


class BmpDeleted(BaseModel):
    booking_id: str
    occurrence_start: MSKDatetime | None = None
    deleted: bool
    "The meeting is gone and the room was sent a cancellation (or it was already gone)"
    error: str | None = None


class BmpRoomWindow(BaseModel):
    room_id: str
    start: MSKDatetime
    end: MSKDatetime


class BmpRoomRelease(BmpRoomWindow):
    released: bool | None
    "False while the room's availability still shows a meeting at exactly this time; None if unknown"
    error: str | None = None


class BmpModifiedOccurrence(BmpPlacement):
    booking_id: str
    original_start: MSKDatetime
    room_response: RoomResponse | None
    participant_emails: list[str]


class BmpBooking(BaseModel):
    """A meeting organized by BMP (an Auto booking) as it is in the BMP calendar."""

    booking_id: str
    uid: str | None
    operation_id: str | None
    room_id: str
    title: str
    "Subject as in Outlook, with the `Auto: ` prefix"
    start: MSKDatetime
    "Start of the meeting, or of the first occurrence of a series"
    end: MSKDatetime
    categories: list[str]
    recurrence: str | None
    "EWS Recurrence XML of a series"
    deleted_occurrences: list[dtm.datetime]
    "Original starts of deleted occurrences of a series"
    modified_occurrences: list[BmpModifiedOccurrence]
    "Modified occurrences with their own rooms and responses"
    room_response: RoomResponse | None
    participant_emails: list[str]
    "Invited people, excluding room resources"
