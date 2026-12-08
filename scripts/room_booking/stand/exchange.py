"""Independent view of Outlook for the stand: what the organizer, the room and the observer calendars contain.

These reads use their own EWS sessions, not the code under test. They establish facts by UID and
exact time, never by the answers of the booking code.
"""

import asyncio
import datetime as dtm
from collections.abc import Callable
from typing import Any

import exchangelib
from pydantic import BaseModel

from scripts.room_booking.stand.run import MSK, PlannedBooking, Run
from scripts.schedule_assistant.diagnose_outlook import calendar_records
from src.room_booking.config_schema import Room
from src.room_booking.modules.bookings.ews_traffic import ews_traffic_tag

AUTO_SUBJECT_PREFIX = "Auto: "
SEARCH_DAY_START = dtm.time(7, 0)
SEARCH_DAY_END = dtm.time(22, 0)
SEARCH_STEP = dtm.timedelta(minutes=30)


async def in_thread[T](tag: str, function: Callable[..., T], *args: Any) -> T:
    """Run blocking exchangelib code; its EWS traffic is tagged with `tag`."""
    token = ews_traffic_tag.set(tag)
    try:
        return await asyncio.to_thread(function, *args)
    finally:
        ews_traffic_tag.reset(token)


def _account(email: str, config: exchangelib.Configuration) -> exchangelib.Account:
    return exchangelib.Account(email, autodiscover=False, access_type=exchangelib.DELEGATE, config=config)


def _config(username: str, password: str) -> exchangelib.Configuration:
    from src.room_booking.config import settings

    return exchangelib.Configuration(
        service_endpoint=settings.exchange.ews_endpoint,
        credentials=exchangelib.Credentials(username, password),
        auth_type=exchangelib.BASIC,
        version=exchangelib.Version(exchangelib.version.EXCHANGE_2016),
        max_connections=2,
        # Throttling (ErrorServerBusy) means the request was not executed: wait out the back-off and retry.
        retry_policy=exchangelib.FaultTolerance(max_wait=900),
    )


class Snapshot(BaseModel):
    """Copies of one booking at one exact time. Cancelled attendee copies are not counted."""

    organizer: int
    room: int
    observer: int | None
    room_response: str | None
    "Room's response as recorded on the organizer item"
    organizer_subjects: list[str]
    room_subjects: list[str]
    observer_cancelled: int | None


class StandExchange:
    def __init__(self, room: Room, *, observer: bool) -> None:
        from src.room_booking.config import settings

        exchange = settings.exchange
        organizer_config = _config(exchange.bmp.username, exchange.bmp.password.get_secret_value())
        self.room = room
        self.organizer_email = exchange.bmp.username
        self.organizer = _account(exchange.bmp.username, organizer_config)
        # BMP has delegate read access to room calendars; this is what diagnose_outlook uses too.
        self.room_account = _account(room.resource_email, organizer_config)
        self.observer_email = exchange.username if observer else None
        self.observer = (
            _account(exchange.username, _config(exchange.username, exchange.password.get_secret_value()))
            if observer
            else None
        )

    @property
    def participant_emails(self) -> list[str]:
        return [self.observer_email] if self.observer_email else []

    # Reads

    def snapshot(self, booking: PlannedBooking, start: dtm.datetime, end: dtm.datetime) -> Snapshot:
        if booking.uid is None:
            raise RuntimeError(f"{booking.key}: UID is unknown; presence cannot be established")

        def exact(items: list[Any]) -> list[Any]:
            return [item for item in items if item.uid == booking.uid and item.start == start and item.end == end]

        organizer = [item for item in exact(calendar_records(self.organizer, start, end)) if not item.is_cancelled]
        room = [item for item in exact(calendar_records(self.room_account, start, end)) if not item.is_cancelled]
        responses = [
            attendee.response_type
            for item in organizer
            for attendee in [*(item.required_attendees or []), *(item.resources or [])]
            if (attendee.mailbox.email_address or "").casefold() == self.room.resource_email.casefold()
        ]
        observer = exact(calendar_records(self.observer, start, end)) if self.observer else None
        return Snapshot(
            organizer=len(organizer),
            room=len(room),
            observer=None if observer is None else sum(not item.is_cancelled for item in observer),
            observer_cancelled=None if observer is None else sum(bool(item.is_cancelled) for item in observer),
            room_response=responses[0] if len(responses) == 1 else None,
            organizer_subjects=[item.subject for item in organizer],
            room_subjects=[item.subject for item in room],
        )

    def observer_copy_id(self, booking: PlannedBooking, start: dtm.datetime) -> str | None:
        """Item id of the observer's copy at this start, also when it is cancelled (for the OWA window)."""
        if self.observer is None or booking.uid is None:
            return None
        end = start + (booking.end - booking.start)
        copies = [
            item
            for item in calendar_records(self.observer, start, end)
            if item.uid == booking.uid and item.start == start
        ]
        return str(copies[0].id) if copies else None

    def room_conflicts(self, start: dtm.datetime, end: dtm.datetime, own_uids: set[str]) -> list[str]:
        """Other meetings in the room overlapping [start, end). The organizer calendar is not checked:
        BMP organizes meetings in many rooms at once, so its own overlaps are not conflicts."""
        return [
            f"{item.start.astimezone(MSK):%Y-%m-%d %H:%M}-{item.end.astimezone(MSK):%H:%M} {item.subject}"
            for item in calendar_records(self.room_account, start, end)
            if not item.is_cancelled and item.start < end and item.end > start and item.uid not in own_uids
        ]

    def find_window(self, not_before: dtm.datetime, length: dtm.timedelta, weeks: int) -> dtm.datetime:
        """Earliest start, on a 30-minute grid between 07:00 and 22:00 MSK, when the room is free
        for `length` in each of `weeks` consecutive weeks."""
        not_before = not_before.astimezone(MSK)
        for day in range(7):
            date = not_before.date() + dtm.timedelta(days=day)
            busy: list[tuple[dtm.datetime, dtm.datetime]] = []
            for week in range(weeks):
                day_start = dtm.datetime.combine(date + dtm.timedelta(weeks=week), dtm.time.min, tzinfo=MSK)
                shift = dtm.timedelta(weeks=week)
                busy.extend(
                    (item.start - shift, item.end - shift)
                    for item in calendar_records(self.room_account, day_start, day_start + dtm.timedelta(days=1))
                    if not item.is_cancelled
                )
            candidate = dtm.datetime.combine(date, SEARCH_DAY_START, tzinfo=MSK)
            while candidate < not_before:
                candidate += SEARCH_STEP
            while candidate + length <= dtm.datetime.combine(date, SEARCH_DAY_END, tzinfo=MSK):
                if not any(start < candidate + length and end > candidate for start, end in busy):
                    return candidate
                candidate += SEARCH_STEP
        raise RuntimeError("No free window for the room in the next 7 days; nothing was written")

    def organizer_items(self, booking: PlannedBooking) -> list[Any]:
        """Organizer masters (or single items) of this booking, found by the operation id that the BMP
        repository saves as an extended property (registered on `CalendarItem` when it is imported)."""
        import src.room_booking.modules.bmp.repository  # noqa: F401

        return list(self.organizer.calendar.filter(operation_id=booking.operation_id))

    # Cleanup

    def cancel_leftover(self, run: Run, booking: PlannedBooking) -> bool:
        """Cancel this booking directly through EWS if the organizer still has it. Returns whether
        a cancellation was sent. Refuses anything that is not unmistakably the stand's own item."""
        items = self.organizer_items(booking)
        if not items:
            return False
        if len(items) != 1:
            raise RuntimeError(f"{booking.key}: {len(items)} organizer items share one operation id")
        item = items[0]
        allowed = {self.room.resource_email.casefold(), *(email.casefold() for email in self.participant_emails)}
        attendees = [*(item.required_attendees or []), *(item.optional_attendees or []), *(item.resources or [])]
        if (
            run.state.marker not in (item.subject or "")
            or booking.operation_id not in (item.subject or "")
            or (item.organizer.email_address or "").casefold() != self.organizer_email.casefold()
            or any((attendee.mailbox.email_address or "").casefold() not in allowed for attendee in attendees)
        ):
            raise RuntimeError(f"{booking.key}: organizer item failed the safety check; cancel it manually")
        booking.uid = booking.uid or item.uid
        item.cancel(new_body=f"Cancelled by the booking stand cleanup ({run.state.run_id})")
        return True

    def remove_observer_copies(self, run: Run) -> int:
        """Move the observer's invitations, cancellations and cancelled copies of this run to Deleted Items."""
        if self.observer is None:
            return 0
        removed = 0
        for folder in (self.observer.inbox, self.observer.calendar):
            for item in folder.filter(subject__contains=run.state.marker):
                if run.state.marker in (item.subject or ""):
                    item.move_to_trash()
                    removed += 1
        return removed
