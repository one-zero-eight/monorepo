"""BMP bookings: the BMP mailbox organizes meetings with rooms on behalf of Schedule Assistant.

Every method returns without waiting for a room response. The
requests and their costs were measured in scripts/room_booking/experiments (see its README.md):

- create: FindItem (is the operation already booked?) + CreateItem with invitations + GetItem (UIDs).
- status: one GetItem with the few fields needed; the room's answer is on the organizer's meeting.
- update: GetItem of current placements and changekeys + one batch of changes to existing items.
  Shortening a series with exceptions deletes the occurrences after the new end instead: rewriting
  the recurrence would drop the exceptions.
- delete: one DeleteItem with cancellations. Unlike UpdateItem or CancelCalendarItem it does not need
  the current changekey, which changes as soon as the room answers.
- occurrences of a series are read by their position (OccurrenceItemId) in one GetItem; a CalendarView
  per date took seconds each.
- list_bookings: FindItem of Auto meetings + GetItem of their series fields.
- released: FreeBusy of the rooms. Exchange applies a cancellation or a move to the room calendar
  minutes later, and some rooms do not apply it at all.

All methods are blocking; call them through `asyncio.to_thread`. When Exchange throttles BMP, they
raise `ErrorServerBusy` without retrying: the request was not executed.
"""

import datetime as dtm
from collections import defaultdict
from itertools import batched
from threading import Lock
from typing import Any, cast
from zoneinfo import ZoneInfo

import exchangelib
import exchangelib.errors
from exchangelib import Q
from exchangelib.extended_properties import ExtendedProperty
from exchangelib.items import (
    MOVE_TO_DELETED_ITEMS,
    NEVER_OVERWRITE,
    SEND_TO_ALL_AND_SAVE_COPY,
    SEND_TO_CHANGED_AND_SAVE_COPY,
)
from exchangelib.recurrence import EndDatePattern, Recurrence, WeeklyPattern

from src.logging_ import logger
from src.room_booking.config import settings
from src.room_booking.config_schema import Room
from src.room_booking.modules.bmp.schemas import (
    BmpBooking,
    BmpCreated,
    BmpCreateRequest,
    BmpDeleted,
    BmpDeleteRequest,
    BmpModifiedOccurrence,
    BmpRoomRelease,
    BmpRoomWindow,
    BmpStatus,
    BmpUpdated,
    BmpUpdateRequest,
    RoomResponse,
)
from src.room_booking.modules.bookings import patch_exchangelib  # noqa: F401 — FreeBusy with a view type
from src.room_booking.modules.bookings.categories import sanitize_exchange_categories
from src.room_booking.modules.bookings.recurrence import recurrence_to_xml
from src.room_booking.modules.bookings.tz_utils import to_msk
from src.room_booking.modules.rooms.repository import room_repository

MSK = ZoneInfo("Europe/Moscow")
AUTO_PREFIX = "Auto: "
AUTO_CATEGORY = "Auto"
CHUNK_SIZE = 16
"Items per CreateItem / GetItem / DeleteItem request"
FREE_BUSY_ROOMS = 16
"Rooms per FreeBusy request"
FREE_BUSY_MAX_DAYS = 60
"Exchange answers FreeBusy for at most 62 days"
OCCURRENCE_GONE = (
    exchangelib.errors.ErrorItemNotFound,
    exchangelib.errors.ErrorCalendarOccurrenceIsDeletedFromRecurrence,
)
STATUS_FIELDS = ["subject", "start", "end", "resources", "required_attendees"]
UPDATE_FIELDS = [
    *STATUS_FIELDS,
    "optional_attendees",
    "location",
    "uid",
    "categories",
    "recurrence",
    "deleted_occurrences",
    "modified_occurrences",
]
LIST_FIELDS = [
    "subject",
    "start",
    "end",
    "uid",
    "categories",
    "operation_id",
    "resources",
    "required_attendees",
    "optional_attendees",
    "recurrence",
    "deleted_occurrences",
    "modified_occurrences",
]


class OperationId(ExtendedProperty):
    """Caller's operation id on the meeting: searchable with FindItem and copied to the room's copy."""

    distinguished_property_set_id = "PublicStrings"
    property_name = "InnoHassleOperationId"
    property_type = "String"


exchangelib.CalendarItem.register("operation_id", OperationId)


def room_and_response(item: Any) -> tuple[Room | None, RoomResponse | None]:
    """The first room among the attendees, and its response recorded on the organizer's meeting."""
    for attendee in [*(item.resources or []), *(item.required_attendees or [])]:
        room = room_repository.get_by_email(attendee.mailbox.email_address or "")
        if room is not None:
            return room, attendee.response_type
    return None, None


def participant_emails(item: Any) -> list[str]:
    """People invited to the meeting, without room mailboxes or duplicate addresses."""
    people: dict[str, str] = {}
    for attendee in [*(item.required_attendees or []), *(item.optional_attendees or [])]:
        email = (attendee.mailbox.email_address or "").strip()
        if email and room_repository.get_by_email(email) is None:
            people.setdefault(email.casefold(), email)
    return list(people.values())


def _email_set(emails: list[str]) -> set[str]:
    return {email.strip().casefold() for email in emails if email.strip()}


def _update_participants(item: Any, desired: list[str]) -> list[str]:
    wanted = {email.strip().casefold(): email.strip() for email in desired if email.strip()}
    if _email_set(participant_emails(item)) == set(wanted):
        return []
    fields = []
    kept_people: set[str] = set()
    for field in ("required_attendees", "optional_attendees"):
        previous = getattr(item, field) or []
        kept = []
        for attendee in previous:
            email = (attendee.mailbox.email_address or "").strip()
            key = email.casefold()
            if not email or room_repository.get_by_email(email) is not None:
                kept.append(attendee)
            elif key in wanted and key not in kept_people:
                kept.append(attendee)
                kept_people.add(key)
        if kept != previous:
            setattr(item, field, kept or None)
            fields.append(field)
    added = [
        exchangelib.Attendee(mailbox=exchangelib.Mailbox(email_address=email))
        for key, email in wanted.items()
        if key not in kept_people
    ]
    if added:
        item.required_attendees = [*(item.required_attendees or []), *added]
        if "required_attendees" not in fields:
            fields.append("required_attendees")
    return fields


def _overlaps(item: Any, start: dtm.datetime, end: dtm.datetime) -> bool:
    """A meeting overlaps the window; a series by its whole range, not only its first occurrence."""
    if any(occurrence.start < end and start < occurrence.end for occurrence in item.modified_occurrences or []):
        return True
    boundary = getattr(item.recurrence, "boundary", None) if item.recurrence else None
    if boundary is None:
        return to_msk(item.start) < end and to_msk(item.end) > start
    series_start = to_msk(boundary.start)
    series_end = getattr(boundary, "end", None)
    if series_end is None:
        return series_start < end
    return series_start < end and to_msk(series_end) + dtm.timedelta(days=1) > start


class UpdateError(Exception):
    """The selected item is not safe to update."""


def _weekly_key(recurrence: Recurrence | None) -> tuple | None:
    if recurrence is None:
        return None
    pattern, boundary = recurrence.pattern, recurrence.boundary
    if not isinstance(pattern, WeeklyPattern) or not isinstance(boundary, EndDatePattern):
        raise UpdateError("Only weekly series with an end date can be updated")
    # EWS parses weekdays as integers, while a requested pattern contains names until serialization.
    weekdays = pattern.get_field_by_fieldname("weekdays").clean(pattern.weekdays)
    start = to_msk(cast(dtm.date, boundary.start)).date()
    end = to_msk(cast(dtm.date, boundary.end)).date()
    return (pattern.interval, tuple(sorted(weekdays)), start, end)


def _series_dates(recurrence: Recurrence) -> list[dtm.date]:
    """Every date of a weekly series in order, deleted ones included: position + 1 is the InstanceIndex."""
    interval, weekdays, first, last = cast(tuple, _weekly_key(recurrence))
    pattern = cast(WeeklyPattern, recurrence.pattern)
    if interval > 1 and pattern.first_day_of_week not in (None, 1, "Monday"):
        raise UpdateError("Only series with weeks starting on Monday can be updated")
    dates = []
    week = first - dtm.timedelta(days=first.weekday())
    while week <= last:
        dates.extend(day for weekday in weekdays if first <= (day := week + dtm.timedelta(days=weekday - 1)) <= last)
        week += dtm.timedelta(weeks=interval)
    return dates


def _expected_matches(
    item: Any, room: Room, recurrence: Recurrence | None, request: BmpUpdateRequest, version: exchangelib.Version
) -> bool:
    expected = request.expected
    if request.participant_emails is not None:
        if expected.participant_emails is None:
            return False
        if _email_set(participant_emails(item)) != _email_set(expected.participant_emails):
            return False
    return (room.id, item.start, item.end, recurrence_to_xml(recurrence, version=version)) == (
        expected.room_id,
        expected.start,
        expected.end,
        expected.recurrence,
    )


def _auto(item: Any) -> bool:
    return AUTO_CATEGORY in (item.categories or []) or (item.subject or "").startswith(AUTO_PREFIX)


class BmpRepository:
    def __init__(self, ews_endpoint: str, email: str, password: str) -> None:
        self.email = email
        self._create_lock = Lock()
        self.account = exchangelib.Account(
            email,
            autodiscover=False,
            access_type=exchangelib.DELEGATE,
            config=exchangelib.Configuration(
                service_endpoint=ews_endpoint,
                credentials=exchangelib.Credentials(email, password),
                auth_type=exchangelib.BASIC,
                version=exchangelib.Version(exchangelib.version.EXCHANGE_2016),
                max_connections=4,
            ),
        )

    def create(self, requests: list[BmpCreateRequest]) -> list[BmpCreated]:
        # A retry can reach this worker before the original request has returned.
        with self._create_lock:
            return self._create(requests)

    def _by_operation_id(self, ids: list[str]) -> dict[str, Any]:
        return {
            item.operation_id: item
            for item in self.account.calendar.filter(operation_id__in=ids).only("operation_id", "uid")
        }

    def _create(self, requests: list[BmpCreateRequest]) -> list[BmpCreated]:
        existing = self._by_operation_id([request.operation_id for request in requests])
        results: dict[str, BmpCreated] = {
            operation_id: BmpCreated(operation_id=operation_id, booking_id=item.id, uid=item.uid, existed=True)
            for operation_id, item in existing.items()
        }
        new = [request for request in requests if request.operation_id not in existing]
        items = []
        for request in new:
            room = room_repository.get_by_id(request.room_id)
            if room is None:
                results[request.operation_id] = BmpCreated(operation_id=request.operation_id, error="Unknown room")
                continue
            items.append((request, self._meeting(request, room)))
        if items:
            try:
                created = self.account.bulk_create(
                    self.account.calendar,
                    [item for _, item in items],
                    send_meeting_invitations=SEND_TO_ALL_AND_SAVE_COPY,
                    chunk_size=CHUNK_SIZE,
                )
            except exchangelib.errors.ErrorInvalidRecipients as error:
                # A non-returnable response error can hide successful sibling responses.
                # Recover only exact operation IDs already in Outlook; never resend an uncertain create.
                submitted = self._by_operation_id([request.operation_id for request, _ in items])
                for request, _ in items:
                    operation_id = request.operation_id
                    if item := submitted.get(operation_id):
                        results[operation_id] = BmpCreated(operation_id=operation_id, booking_id=item.id, uid=item.uid)
                    else:
                        results[operation_id] = BmpCreated(
                            operation_id=operation_id,
                            error=f"{error}. This booking was not found; check Outlook before resending.",
                        )
                return [results[request.operation_id] for request in requests]
            saved = [result for result in created if not isinstance(result, Exception)]
            uids = {}
            if saved:
                try:
                    for fetched in self.account.fetch(ids=saved, only_fields=["uid"], chunk_size=CHUNK_SIZE):
                        if not isinstance(fetched, Exception):
                            uids[fetched.id] = fetched.uid
                except exchangelib.errors.EWSError:
                    # UID lookup is enrichment. CreateItem has already sent the invitations.
                    logger.warning("Could not look up UIDs for created BMP bookings", exc_info=True)
            for (request, _), result in zip(items, created, strict=True):
                if isinstance(result, Exception):
                    results[request.operation_id] = BmpCreated(operation_id=request.operation_id, error=str(result))
                else:
                    results[request.operation_id] = BmpCreated(
                        operation_id=request.operation_id, booking_id=result.id, uid=uids.get(result.id)
                    )
        return [results[request.operation_id] for request in requests]

    def _meeting(self, request: BmpCreateRequest, room: Room) -> exchangelib.CalendarItem:
        footer = (
            f"Booking on behalf of BMP Specialist ({self.email})\n"
            f"Provider: https://innohassle.ru/room-booking\n\n"
            f"View full room schedule at https://innohassle.ru/room-booking/rooms/{room.id}"
        )
        description = (request.description or "").strip()
        return exchangelib.CalendarItem(
            account=self.account,
            folder=self.account.calendar,
            subject=f"{AUTO_PREFIX}{request.title}",
            start=exchangelib.EWSDateTime.from_datetime(to_msk(request.start)),
            end=exchangelib.EWSDateTime.from_datetime(to_msk(request.end)),
            body=f"{description}\n\n{footer}" if description else footer,
            location=f"{room.title} ({self.email})",
            resources=[exchangelib.Attendee(mailbox=exchangelib.Mailbox(email_address=room.resource_email))],
            required_attendees=[
                exchangelib.Attendee(mailbox=exchangelib.Mailbox(email_address=email))
                for email in request.participant_emails
            ]
            or None,
            recurrence=request.recurrence.to_exchangelib_recurrence() if request.recurrence else None,
            categories=[AUTO_CATEGORY, *(sanitize_exchange_categories(request.categories) or [])],
            operation_id=request.operation_id,
        )

    def status(self, booking_ids: list[str]) -> list[BmpStatus]:
        statuses = []
        fetched_items = self.account.fetch(
            ids=[(booking_id, None) for booking_id in booking_ids], only_fields=STATUS_FIELDS, chunk_size=CHUNK_SIZE
        )
        for booking_id, item in zip(booking_ids, fetched_items, strict=True):
            if isinstance(item, exchangelib.errors.ErrorItemNotFound):
                statuses.append(BmpStatus(booking_id=booking_id, exists=False))
            elif isinstance(item, Exception):
                statuses.append(BmpStatus(booking_id=booking_id, exists=True, error=str(item)))
            else:
                room, response = room_and_response(item)
                statuses.append(
                    BmpStatus(
                        booking_id=booking_id,
                        exists=True,
                        room_id=room.id if room else None,
                        title=item.subject,
                        start=item.start,
                        end=item.end,
                        room_response=response,
                    )
                )
        return statuses

    def update(self, requests: list[BmpUpdateRequest]) -> list[BmpUpdated]:
        """Change existing meetings with fresh changekeys; never create a new organizer item."""
        return [
            result
            for offset in range(0, len(requests), CHUNK_SIZE)
            for result in self._update_batch(requests[offset : offset + CHUNK_SIZE])
        ]

    def _update_batch(self, requests: list[BmpUpdateRequest]) -> list[BmpUpdated]:
        results: dict[int, BmpUpdated] = {}
        pending = list(enumerate(requests))
        trims: list[tuple[int, str, list[Any]]] = []
        # Two writes at most. A final read resolves partial success if the second batch also raises.
        for attempt in range(3):
            changes = []
            if not pending:
                break
            masters = self.account.fetch(
                ids=[(request.booking_id, None) for _, request in pending],
                only_fields=UPDATE_FIELDS,
                chunk_size=CHUNK_SIZE,
            )
            for (index, request), master in zip(pending, masters, strict=True):
                try:
                    if isinstance(master, Exception):
                        raise UpdateError(str(master))
                    if not _auto(master):
                        raise UpdateError("Not an Auto booking")
                    tail = self._tail_to_delete(master, request)
                    if tail is not None:
                        trims.append((index, str(master.id), tail))
                        continue
                    item = self._update_item(master, request)
                    fields = self._apply_update(item, request)
                except UpdateError as error:
                    results[index] = BmpUpdated(booking_id=request.booking_id, updated=False, error=str(error))
                    continue
                if not fields:
                    results[index] = BmpUpdated(booking_id=str(item.id), updated=True)
                elif attempt == 2:
                    results[index] = BmpUpdated(
                        booking_id=str(item.id), updated=False, error="Concurrent Outlook changes prevented the update"
                    )
                else:
                    changes.append((index, request, item, fields))
            pending = []
            if not changes:
                continue
            by_mode = defaultdict(list)
            for change in changes:
                fields = change[3]
                mode = (
                    SEND_TO_CHANGED_AND_SAVE_COPY
                    if set(fields) <= {"required_attendees", "optional_attendees"}
                    else SEND_TO_ALL_AND_SAVE_COPY
                )
                by_mode[mode].append(change)
            for mode, group in by_mode.items():
                try:
                    updated = self.account.bulk_update(
                        [(item, fields) for _, _, item, fields in group],
                        conflict_resolution=NEVER_OVERWRITE,
                        send_meeting_invitations_or_cancellations=mode,
                        chunk_size=CHUNK_SIZE,
                    )
                except exchangelib.errors.ErrorIrresolvableConflict:
                    # Some sibling items may already have changed. Re-read this group;
                    # _apply_update skips successful writes, including sent invitations.
                    pending.extend((index, request) for index, request, _, _ in group)
                    continue
                for (index, request, _, _), result in zip(group, updated, strict=True):
                    if attempt == 0 and isinstance(result, exchangelib.errors.ErrorIrresolvableConflict):
                        pending.append((index, request))
                    elif isinstance(result, Exception):
                        results[index] = BmpUpdated(booking_id=request.booking_id, updated=False, error=str(result))
                    else:
                        results[index] = BmpUpdated(booking_id=result[0], updated=True)
        deleting = [occurrence for _, _, tail in trims for occurrence in tail]
        deleted = iter(
            self.account.bulk_delete(
                ids=deleting,
                delete_type=MOVE_TO_DELETED_ITEMS,
                send_meeting_cancellations=SEND_TO_ALL_AND_SAVE_COPY,
                chunk_size=CHUNK_SIZE,
            )
            if deleting
            else []
        )
        for index, master_id, tail in trims:
            errors = [
                str(result)
                for result in (next(deleted) for _ in tail)
                if result is not True and not isinstance(result, OCCURRENCE_GONE)
            ]
            results[index] = BmpUpdated(booking_id=master_id, updated=not errors, error="; ".join(errors) or None)
        return [results[index] for index in range(len(requests))]

    def _tail_to_delete(self, master: Any, request: BmpUpdateRequest) -> list[Any] | None:
        """Occurrences to delete when this request only moves the end of a series with exceptions earlier.

        None for every other request. Rewriting the recurrence of such a series would drop its exceptions,
        so the occurrences after the new end are deleted instead and the earlier ones stay as they are.
        """
        if request.occurrence_start is not None or request.recurrence is None or master.recurrence is None:
            return None
        if not (master.modified_occurrences or master.deleted_occurrences):
            return None
        room, _ = room_and_response(master)
        if room is None or (room.id, master.start, master.end) != (request.room_id, request.start, request.end):
            raise UpdateError("A series with exceptions can only be shortened, not moved")
        interval, weekdays, first, last = cast(tuple, _weekly_key(master.recurrence))
        target = cast(tuple, _weekly_key(request.recurrence.to_exchangelib_recurrence()))
        if target[:3] != (interval, weekdays, first) or target[3] > last:
            raise UpdateError("A series with exceptions can only be shortened, not moved")
        if not _expected_matches(master, room, master.recurrence, request, self.account.version):
            raise UpdateError("Booking changed in Outlook; refresh the review")
        if request.participant_emails is not None and _email_set(request.participant_emails) != _email_set(
            participant_emails(master)
        ):
            raise UpdateError("Change participants separately from shortening a series with exceptions")
        end = target[3]
        time = to_msk(master.start).time()
        regular = self._regular_occurrences(
            master,
            [dtm.datetime.combine(day, time, tzinfo=MSK) for day in _series_dates(master.recurrence) if day > end],
            ["start"],
        )
        moved = [
            (occurrence.id, None)
            for occurrence in master.modified_occurrences or []
            if to_msk(occurrence.start).date() > end
        ]
        # Deleted ones are gone already: a retry after a partial write finds a shorter tail or none.
        return [occurrence for occurrence in regular if occurrence is not None] + moved

    def _regular_occurrences(self, master: Any, starts: list[dtm.datetime], fields: list[str]) -> list[Any | None]:
        """Unmodified occurrences of a series at these original starts, in one GetItem; None where there is none."""
        time = to_msk(master.start).time()
        dates = _series_dates(master.recurrence)
        skipped = {occurrence.start for occurrence in master.deleted_occurrences or []}
        skipped |= {occurrence.original_start for occurrence in master.modified_occurrences or []}
        indexes: list[int | None] = []
        for start in map(to_msk, starts):
            regular = start.time() == time and start not in skipped and start.date() in dates
            indexes.append(dates.index(start.date()) + 1 if regular else None)
        wanted = [index for index in indexes if index is not None]
        fetched = iter(
            self.account.fetch(
                ids=[master.occurrence(index) for index in wanted], only_fields=fields, chunk_size=CHUNK_SIZE
            )
            if wanted
            else []
        )
        result = []
        for start, index in zip(starts, indexes, strict=True):
            item = next(fetched) if index is not None else None
            if isinstance(item, OCCURRENCE_GONE):
                item = None
            elif isinstance(item, Exception):
                raise item
            # The position was computed from the recurrence; the start Exchange returns must agree with it.
            if item is not None and item.start != start:
                raise UpdateError(f"Occurrence {index} of the series does not start at {to_msk(start):%Y-%m-%d %H:%M}")
            result.append(item)
        return result

    def _update_item(self, master: Any, request: BmpUpdateRequest) -> Any:
        start = request.occurrence_start
        if start is None:
            if master.modified_occurrences or master.deleted_occurrences:
                raise UpdateError("Cannot replace the recurrence of a series with exceptions")
            return master
        if master.recurrence is None or request.recurrence is not None:
            raise UpdateError("An occurrence update must target a series and have no recurrence")
        item_id = next(
            (occurrence.id for occurrence in master.modified_occurrences or [] if occurrence.original_start == start),
            None,
        )
        if item_id is None:
            [item] = self._regular_occurrences(master, [start], UPDATE_FIELDS)
        else:
            [item] = self.account.fetch(ids=[(item_id, None)], only_fields=UPDATE_FIELDS)
        if item is None:
            raise UpdateError("The occurrence no longer exists")
        if isinstance(item, Exception):
            raise UpdateError(str(item))
        return item

    def _apply_update(self, item: Any, request: BmpUpdateRequest) -> list[str]:
        room, _ = room_and_response(item)
        target_room = room_repository.get_by_id(request.room_id)
        if room is None or target_room is None:
            raise UpdateError("Unknown room")
        recurrence = item.recurrence if request.occurrence_start is None else None
        target = request.recurrence.to_exchangelib_recurrence() if request.recurrence else None
        if (recurrence is None) != (target is None):
            raise UpdateError("Cannot change a single booking into a series or vice versa")
        same_recurrence = _weekly_key(recurrence) == _weekly_key(target)
        same_participants = request.participant_emails is None or _email_set(request.participant_emails) == _email_set(
            participant_emails(item)
        )
        if (
            (room.id, item.start, item.end) == (target_room.id, request.start, request.end)
            and same_recurrence
            and same_participants
        ):
            return []
        if request.participant_emails is not None and any(
            room_repository.get_by_email(email.strip()) is not None for email in request.participant_emails
        ):
            raise UpdateError("Room mailboxes must remain resources, not invited people")
        if not _expected_matches(item, room, recurrence, request, self.account.version):
            raise UpdateError("Booking changed in Outlook; refresh the review")

        fields = []
        for field in ("start", "end"):
            value = getattr(request, field)
            if getattr(item, field) != value:
                setattr(item, field, exchangelib.EWSDateTime.from_datetime(to_msk(value)))
                fields.append(field)
        if not same_recurrence:
            item.recurrence = target
            fields.append("recurrence")
        if room.id != target_room.id:
            old_email = room.resource_email.casefold()
            attendees = [*(item.resources or []), *(item.required_attendees or [])]
            room_emails = {
                email.casefold()
                for attendee in attendees
                if (email := attendee.mailbox.email_address) and room_repository.get_by_email(email)
            }
            if room_emails != {old_email}:
                raise UpdateError("Cannot replace the room of a meeting with multiple rooms")

            def keep(attendee: Any) -> bool:
                return (attendee.mailbox.email_address or "").casefold() != old_email

            item.resources = [
                *filter(keep, item.resources or []),
                exchangelib.Attendee(mailbox=exchangelib.Mailbox(email_address=target_room.resource_email)),
            ]
            fields.extend(["resources", "location"])
            if item.required_attendees and not all(map(keep, item.required_attendees)):
                item.required_attendees = list(filter(keep, item.required_attendees))
                fields.append("required_attendees")
            item.location = f"{target_room.title} ({self.email})"
        if request.participant_emails is not None:
            fields.extend(_update_participants(item, request.participant_emails))
        return list(dict.fromkeys(fields))

    def delete(self, requests: list[BmpDeleteRequest]) -> list[BmpDeleted]:
        results: dict[int, BmpDeleted] = {}
        targets: list[tuple[int, str]] = []
        for index, request in enumerate(requests):
            if request.occurrence_start is None:
                targets.append((index, request.booking_id))
                continue
            occurrence_id = self._occurrence_id(request.booking_id, to_msk(request.occurrence_start))
            if occurrence_id is None:
                results[index] = BmpDeleted(
                    booking_id=request.booking_id,
                    occurrence_start=request.occurrence_start,
                    deleted=False,
                    error="No occurrence of this series starts at that time",
                )
            else:
                targets.append((index, occurrence_id))
        if targets:
            deleted = self.account.bulk_delete(
                ids=[(item_id, None) for _, item_id in targets],
                delete_type=MOVE_TO_DELETED_ITEMS,
                send_meeting_cancellations=SEND_TO_ALL_AND_SAVE_COPY,
                chunk_size=CHUNK_SIZE,
            )
            for (index, _), result in zip(targets, deleted, strict=True):
                # Already gone is the state the caller asked for.
                ok = result is True or isinstance(result, OCCURRENCE_GONE)
                results[index] = BmpDeleted(
                    booking_id=requests[index].booking_id,
                    occurrence_start=requests[index].occurrence_start,
                    deleted=ok,
                    error=None if ok else str(result),
                )
        return [results[index] for index in range(len(requests))]

    def _occurrence_id(self, series_id: str, start: dtm.datetime) -> str | None:
        """Item id of the occurrence of a series that starts at `start`: an edited one, or by its position."""
        [series] = self.account.fetch(
            ids=[(series_id, None)], only_fields=["start", "recurrence", "deleted_occurrences", "modified_occurrences"]
        )
        if isinstance(series, Exception):
            raise series
        if series.recurrence is None:
            return None
        for occurrence in series.modified_occurrences or []:
            if occurrence.start == start:
                return str(occurrence.id)
        try:
            [item] = self._regular_occurrences(series, [start], ["start"])
        except UpdateError:
            return None
        return str(item.id) if item is not None else None

    def released(self, windows: list[BmpRoomWindow]) -> list[BmpRoomRelease]:
        """Whether each room no longer has a meeting at exactly this time, by FreeBusy of the rooms.

        An exact start and end identify the vacated reservation well: another booking at exactly the
        same minutes right after a move or cancellation is unlikely, and it would be reported as held.
        """
        results: list[BmpRoomRelease | None] = [None] * len(windows)
        known = []
        for index, window in enumerate(windows):
            room = room_repository.get_by_id(window.room_id)
            if room is None:
                results[index] = BmpRoomRelease(**window.model_dump(), released=None, error="Unknown room")
            else:
                known.append((index, window, room))
        known.sort(key=lambda entry: entry[1].start)
        spans: list[list[tuple[int, BmpRoomWindow, Room]]] = []
        for entry in known:
            if spans and entry[1].end - spans[-1][0][1].start <= dtm.timedelta(days=FREE_BUSY_MAX_DAYS):
                spans[-1].append(entry)
            else:
                spans.append([entry])
        for span in spans:
            by_room: dict[str, list[tuple[int, BmpRoomWindow]]] = defaultdict(list)
            emails = {}
            for index, window, room in span:
                by_room[room.id].append((index, window))
                emails[room.id] = room.resource_email
            start = min(window.start for _, window, _ in span)
            end = max(window.end for _, window, _ in span)
            for rooms in batched(sorted(by_room), FREE_BUSY_ROOMS):
                views = self.account.protocol.get_free_busy_info(
                    accounts=[(emails[room_id], "Resource", False) for room_id in rooms],
                    start=exchangelib.EWSDateTime.from_datetime(to_msk(start)),
                    end=exchangelib.EWSDateTime.from_datetime(to_msk(end)),
                    requested_view="Detailed",
                )
                for room_id, view in zip(rooms, views, strict=True):
                    if isinstance(view, Exception) or view.view_type not in ("Detailed", "DetailedMerged"):
                        error = str(view) if isinstance(view, Exception) else "No detailed availability"
                        for index, window in by_room[room_id]:
                            results[index] = BmpRoomRelease(**window.model_dump(), released=None, error=error)
                        continue
                    held = {
                        (to_msk(event.start), to_msk(event.end))
                        for event in view.calendar_events or []
                        if event.busy_type != "Free"
                    }
                    for index, window in by_room[room_id]:
                        released = (window.start, window.end) not in held
                        results[index] = BmpRoomRelease(**window.model_dump(), released=released)
        return [cast(BmpRoomRelease, result) for result in results]

    def list_bookings(self, start: dtm.datetime, end: dtm.datetime) -> list[BmpBooking]:
        items = self.account.calendar.filter(
            Q(categories__contains=AUTO_CATEGORY) | Q(subject__startswith=AUTO_PREFIX)
        ).only(*LIST_FIELDS)
        bookings = []
        exceptions = []
        for item in items:
            if not _overlaps(item, start, end):
                continue
            room, response = room_and_response(item)
            if room is None:
                continue
            exceptions.extend((len(bookings), occurrence) for occurrence in item.modified_occurrences or [])
            bookings.append(
                BmpBooking(
                    booking_id=str(item.id),
                    uid=item.uid,
                    operation_id=item.operation_id,
                    room_id=room.id,
                    title=item.subject or "",
                    start=item.start,
                    end=item.end,
                    categories=list(item.categories or []),
                    recurrence=recurrence_to_xml(item.recurrence, version=self.account.version),
                    deleted_occurrences=[occurrence.start for occurrence in item.deleted_occurrences or []],
                    modified_occurrences=[],
                    room_response=response,
                    participant_emails=participant_emails(item),
                )
            )
        if exceptions:
            modified = self.account.fetch(
                ids=[(occurrence.id, None) for _, occurrence in exceptions],
                only_fields=[*STATUS_FIELDS, "optional_attendees"],
                chunk_size=CHUNK_SIZE,
            )
            for (index, occurrence), item in zip(exceptions, modified, strict=True):
                if isinstance(item, Exception):
                    raise item
                room, response = room_and_response(item)
                if room is None:
                    bookings[index].deleted_occurrences.append(occurrence.original_start)
                else:
                    bookings[index].modified_occurrences.append(
                        BmpModifiedOccurrence(
                            booking_id=str(item.id),
                            original_start=occurrence.original_start,
                            room_id=room.id,
                            start=item.start,
                            end=item.end,
                            room_response=response,
                            participant_emails=participant_emails(item),
                        )
                    )
        return bookings


bmp_repository = BmpRepository(
    settings.exchange.ews_endpoint,
    settings.exchange.bmp.username,
    settings.exchange.bmp.password.get_secret_value(),
)
