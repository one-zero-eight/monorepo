"""
BMP bookings: meetings organized by the BMP mailbox for Schedule Assistant.

Endpoints submit changes without waiting for the room. A room answers minutes later (`Accept`,
`Tentative` while a person must approve, or `Decline`); the answer is on the organizer's meeting
returned by the list and status endpoints.

Creating is idempotent by `operation_id`: sending an operation again returns the existing meeting
(`existed: true`) and sends nothing. An update checks the original placement before changing the
existing organizer item, and a retry finds an applied change and sends nothing. Participant-only
changes notify only added and removed people; the review must include their previous addresses.
The list endpoint returns the invited people on each master and edited occurrence. Moving to a different
room notifies the old and new rooms; it does not cancel the organizer meeting. Deleting sends
cancellations and treats a missing meeting as deleted. Every write can therefore be sent again.

A successful write does not mean the room calendar has changed. Exchange applies moves and
cancellations to the room calendars minutes later, and some rooms do not apply them. `released`
reads the rooms' availability to tell when a vacated time is actually free.

When Exchange throttles the BMP mailbox, or the connection to it fails on the way, an endpoint
answers 503 with `Retry-After` (seconds). Some requests of the batch may have been executed;
send the batch again after the pause.
"""

import asyncio
import datetime as dtm
import math
from collections.abc import Callable
from typing import Annotated

import exchangelib.errors
from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from src.room_booking.dependencies import S2SDep
from src.room_booking.modules.bmp.repository import bmp_repository
from src.room_booking.modules.bmp.schemas import (
    BmpBooking,
    BmpCreated,
    BmpCreateRequest,
    BmpDeleted,
    BmpDeleteRequest,
    BmpRoomRelease,
    BmpRoomWindow,
    BmpStatus,
    BmpUpdated,
    BmpUpdateRequest,
)
from src.room_booking.modules.bookings.tz_utils import MSKDatetime

MAX_BATCH = 50
MAX_WINDOWS = 500
DEFAULT_BACK_OFF_S = 60
"When Exchange throttles without saying for how long"
TRANSIENT_RETRY_S = 15
"After a dropped connection or a transient server error"
TRANSIENT_ERRORS = (
    exchangelib.errors.ErrorTimeoutExpired,
    exchangelib.errors.ErrorInternalServerTransientError,
)
"exchangelib raises these for connections reset or timed out on the way, and for transient 5xx"

router = APIRouter(tags=["BMP Specialist"], prefix="/s2s/bmp")

BatchSize = Field(min_length=1, max_length=MAX_BATCH)


async def _exchange[T](function: Callable[..., T], *args: object) -> T:
    try:
        return await asyncio.to_thread(function, *args)
    except exchangelib.errors.ErrorServerBusy as error:
        seconds = math.ceil(error.back_off or DEFAULT_BACK_OFF_S)
        raise HTTPException(
            503, f"Exchange throttles BMP; retry in {seconds} s", headers={"Retry-After": str(seconds)}
        ) from error
    except TRANSIENT_ERRORS as error:
        raise HTTPException(
            503,
            f"Exchange connection failed; retry in {TRANSIENT_RETRY_S} s",
            headers={"Retry-After": str(TRANSIENT_RETRY_S)},
        ) from error


@router.post("/bookings")
async def create_bookings(auth: S2SDep, requests: Annotated[list[BmpCreateRequest], BatchSize]) -> list[BmpCreated]:
    """Create meetings with invitations to their rooms; results are in the order of the requests."""
    for request in requests:
        if request.start >= request.end:
            raise HTTPException(400, f"{request.operation_id}: start must be before end")
    if len({request.operation_id for request in requests}) != len(requests):
        raise HTTPException(400, "operation_id must be unique within a batch")
    for request in requests:
        auth.audit_target("room-booking.bmp.create", {"operation_id": request.operation_id, "room_id": request.room_id})
    return await _exchange(bmp_repository.create, requests)


@router.post("/bookings/status")
async def booking_status(auth: S2SDep, booking_ids: Annotated[list[str], BatchSize]) -> list[BmpStatus]:
    """Whether each meeting still exists, and the room's answer."""
    for booking_id in booking_ids:
        auth.audit_target("room-booking.bmp.status", {"booking_id": booking_id})
    return await _exchange(bmp_repository.status, booking_ids)


@router.post("/bookings/update")
async def update_bookings(auth: S2SDep, requests: Annotated[list[BmpUpdateRequest], BatchSize]) -> list[BmpUpdated]:
    """Change existing meetings or occurrences; send updates to attendees without creating new meetings.

    Shortening a series with edited or deleted occurrences deletes its occurrences after the new end
    and keeps the recurrence, which would otherwise lose the edits.
    """
    identities = {(request.booking_id, request.occurrence_start) for request in requests}
    if len(identities) != len(requests):
        raise HTTPException(400, "Each booking or occurrence may appear only once in a batch")
    for request in requests:
        if request.participant_emails is not None and request.expected.participant_emails is None:
            raise HTTPException(400, "Current participant_emails are required when changing invitations")
        if request.occurrence_start is not None and (request.booking_id, None) in identities:
            raise HTTPException(400, "Do not update a series and its occurrence in the same batch")
        if request.start >= request.end:
            raise HTTPException(400, "Start must be before end")
        if (
            request.recurrence
            and not request.recurrence.start_date <= request.start.date() <= request.recurrence.until_date
        ):
            raise HTTPException(400, "The first meeting must be within the series dates")
    for request in requests:
        auth.audit_target("room-booking.bmp.update", {"booking_id": request.booking_id})
    return await _exchange(bmp_repository.update, requests)


@router.post("/bookings/delete")
async def delete_bookings(auth: S2SDep, requests: Annotated[list[BmpDeleteRequest], BatchSize]) -> list[BmpDeleted]:
    """Delete meetings, series or single occurrences, sending cancellations to the rooms."""
    for request in requests:
        auth.audit_target("room-booking.bmp.delete", {"booking_id": request.booking_id})
    return await _exchange(bmp_repository.delete, requests)


@router.post("/bookings/released")
async def room_release(
    auth: S2SDep, windows: Annotated[list[BmpRoomWindow], Field(min_length=1, max_length=MAX_WINDOWS)]
) -> list[BmpRoomRelease]:
    """Whether rooms are free again at times that a move or cancellation vacated.

    A window counts as held while the room's availability shows a meeting with exactly its start and end.
    """
    for window in windows:
        if window.start >= window.end:
            raise HTTPException(400, "Start must be before end")
    for window in windows:
        auth.audit_target("room-booking.bmp.released", {"room_id": window.room_id})
    return await _exchange(bmp_repository.released, windows)


@router.get("/bookings")
async def list_bookings(
    auth: S2SDep,
    start: Annotated[MSKDatetime, Query()],
    end: Annotated[MSKDatetime, Query()],
) -> list[BmpBooking]:
    """BMP meetings (Auto bookings) overlapping the window; a series is listed once, by its master."""
    if start >= end:
        raise HTTPException(400, "Start must be before end")
    if end - start > dtm.timedelta(days=366):
        raise HTTPException(400, "The window must be at most a year")
    auth.audit_target("room-booking.bmp.list", {"start": start.isoformat(), "end": end.isoformat()})
    return await _exchange(bmp_repository.list_bookings, start, end)
