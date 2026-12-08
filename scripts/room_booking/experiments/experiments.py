"""EWS experiments for BMP bookings in room 209. One function per question; results in reports/experiments/."""

import datetime as dtm

import exchangelib
import exchangelib.errors
from exchangelib.extended_properties import ExtendedProperty
from exchangelib.recurrence import EndDatePattern, Recurrence, WeeklyPattern

from scripts.room_booking.experiments.lab import MSK, SEND, Lab
from scripts.schedule_assistant.diagnose_outlook import calendar_records

HALF_HOUR = dtm.timedelta(minutes=30)


def create(lab: Lab) -> None:
    """One meeting, invitations sent by the same save(). What is known right away, when does the room answer?"""
    start = lab.slot()
    item = lab.item("create", start)
    with lab.step("save with invitations") as notes:
        item.save(send_meeting_invitations=SEND)
        notes.update(id_known=item.id is not None, uid_known=item.uid is not None)
    with lab.step("fetch only uid") as notes:
        uid = lab.uid(item)
        notes["uid"] = uid
    with lab.step("refresh (all fields)") as notes:
        item.refresh()
        notes.update(type=item.type, meeting_request_was_sent=item.meeting_request_was_sent)
    lab.wait("copy in room calendar", lambda: len(lab.room_copies(uid, start, start + HALF_HOUR)) or None)
    lab.wait("room response on organizer item", lambda: lab.answered(item))
    lab.wait("response message in BMP inbox", lambda: lab.inbox_messages() or None)
    with lab.step("cancel()"):
        item.cancel()
    lab.wait("room copy gone", lambda: True if not lab.room_copies(uid, start, start + HALF_HOUR) else None)


def bulk(lab: Lab) -> None:
    """Four meetings in one CreateItem with invitations, then one DeleteItem with cancellations."""
    start = lab.slot(count=4)
    items = [lab.item(f"bulk {index}", start + HALF_HOUR * index) for index in range(4)]
    with lab.step("bulk_create 4 with invitations") as notes:
        results = lab.bmp.bulk_create(lab.bmp.calendar, items, send_meeting_invitations=SEND)
        notes["errors"] = [str(result) for result in results if isinstance(result, Exception)]
    with lab.step("fetch uids of 4 (one GetItem)") as notes:
        uids = [fetched.uid for fetched in lab.bmp.fetch(ids=results, only_fields=["uid"])]
        notes["uids"] = len(set(uids))
    windows = [(start + HALF_HOUR * index, start + HALF_HOUR * (index + 1)) for index in range(4)]
    lab.wait(
        "all 4 copies in room calendar",
        lambda: all(lab.room_copies(uid, *window) for uid, window in zip(uids, windows, strict=True)) or None,
    )
    lab.wait("all 4 room responses", lambda: lab.answered(*results))
    with lab.step("bulk_delete 4 with cancellations (move to Deleted Items)") as notes:
        deleted = lab.bmp.bulk_delete(
            ids=results, delete_type=exchangelib.items.MOVE_TO_DELETED_ITEMS, send_meeting_cancellations=SEND
        )
        notes["results"] = [str(result) for result in deleted]
    lab.wait(
        "all 4 room copies gone",
        lambda: (
            True if not any(lab.room_copies(uid, *window) for uid, window in zip(uids, windows, strict=True)) else None
        ),
    )


class OperationId(ExtendedProperty):
    """Our own searchable property on the organizer item."""

    distinguished_property_set_id = "PublicStrings"
    property_name = "InnoHassleOperationId"
    property_type = "String"


def identity(lab: Lab) -> None:
    """How to find our meeting again: extended property, category, UID, subject. What reaches the room copy?"""
    exchangelib.CalendarItem.register("operation_id", OperationId)
    try:
        operation = f"op-{lab.marker.split()[-1]}"
        category = f"InnoHassleOperation:{operation}"
        start = lab.slot()
        item = lab.item("identity", start, categories=[category], operation_id=operation)
        with lab.step("save with invitations, category and extended property"):
            item.save(send_meeting_invitations=SEND)
        uid = lab.uid(item)
        searches = {
            "extended property": lambda: lab.bmp.calendar.filter(operation_id=operation),
            "category": lambda: lab.bmp.calendar.filter(categories__contains=category),
            "subject contains": lambda: lab.bmp.calendar.filter(subject__contains=lab.marker),
            "uid": lambda: lab.bmp.calendar.filter(uid=uid),
        }
        for name, search in searches.items():
            with lab.step(f"find by {name}") as notes:
                try:
                    notes["found"] = len(list(search().only("id")))
                except Exception as error:  # noqa: BLE001 — which searches Exchange refuses is the result
                    notes["error"] = f"{type(error).__name__}: {error}"
        lab.wait("copy in room calendar", lambda: len(lab.room_copies(uid, start, start + HALF_HOUR)) or None)
        with lab.step("room copy: category and extended property") as notes:
            [copy] = [
                copy
                for copy in lab.room.calendar.view(
                    start=exchangelib.EWSDateTime.from_datetime(start),
                    end=exchangelib.EWSDateTime.from_datetime(start + HALF_HOUR),
                ).only("uid", "categories", "operation_id", "subject", "organizer")
                if copy.uid == uid
            ]
            notes.update(
                categories=copy.categories,
                operation_id=copy.operation_id,
                subject=copy.subject,
                organizer=copy.organizer.email_address if copy.organizer else None,
            )
        with lab.step("cancel()"):
            item.cancel()
    finally:
        exchangelib.CalendarItem.deregister("operation_id")


def update(lab: Lab) -> None:
    """Move a meeting by 30 minutes and rename it. Does the room follow and answer again?"""
    start = lab.slot(count=2)
    item = lab.item("update", start)
    with lab.step("save with invitations"):
        item.save(send_meeting_invitations=SEND)
    uid = lab.uid(item)
    lab.wait("room response", lambda: lab.answered(item))
    item.start, item.end = item.start + HALF_HOUR, item.end + HALF_HOUR
    item.subject = f"{item.subject} moved"
    with lab.step("save with the changekey from creation") as notes:
        # The room's answer changes the organizer item, so this changekey is stale by now.
        try:
            item.save(update_fields=["start", "end", "subject"], send_meeting_invitations=SEND)
            notes["saved"] = True
        except exchangelib.errors.ErrorIrresolvableConflict as error:
            notes["error"] = type(error).__name__
    with lab.step("fetch only changekey, save again") as notes:
        [fresh] = lab.bmp.fetch(ids=[item], only_fields=["changekey"])
        item.changekey = fresh.changekey
        item.save(update_fields=["start", "end", "subject"], send_meeting_invitations=SEND)
        notes["response right after"] = lab.room_responses([item])[0]
    lab.wait(
        "room copy at the new time", lambda: len(lab.room_copies(uid, start + HALF_HOUR, start + 2 * HALF_HOUR)) or None
    )
    lab.wait("old time free in room", lambda: True if not lab.room_copies(uid, start, start + HALF_HOUR) else None)
    lab.wait("room answers again", lambda: lab.answered(item))
    with lab.step("BMP inbox messages") as notes:
        notes["messages"] = [(message["item_class"], message["subject"]) for message in lab.inbox_messages()]
    with lab.step("cancel() after fetching changekey"):
        [fresh] = lab.bmp.fetch(ids=[item], only_fields=["changekey"])
        fresh.cancel()


def recurring(lab: Lab) -> None:
    """Weekly series of 3: delete one occurrence, move another, cancel the series."""
    start = lab.slot(weeks=3)
    recurrence = Recurrence(
        pattern=WeeklyPattern(interval=1, weekdays=[start.isoweekday()]),
        boundary=EndDatePattern(start=start.date(), end=start.date() + dtm.timedelta(weeks=2)),
    )
    item = lab.item("recurring", start, recurrence=recurrence)
    with lab.step("save series with invitations"):
        item.save(send_meeting_invitations=SEND)
    uid = lab.uid(item)

    def window(week: int, shift: dtm.timedelta = dtm.timedelta()) -> tuple[dtm.datetime, dtm.datetime]:
        return start + dtm.timedelta(weeks=week) + shift, start + dtm.timedelta(weeks=week) + HALF_HOUR + shift

    lab.wait("3 copies in room calendar", lambda: all(lab.room_copies(uid, *window(week)) for week in range(3)) or None)
    lab.wait("room response", lambda: lab.answered(item))
    with lab.step("delete occurrence 2 with cancellation"):
        item.occurrence(2).delete(send_meeting_cancellations=SEND)
    lab.wait("occurrence 2 gone in room", lambda: True if not lab.room_copies(uid, *window(1)) else None)
    with lab.step("room still has occurrences 1 and 3") as notes:
        notes["present"] = [bool(lab.room_copies(uid, *window(week))) for week in (0, 2)]
    with lab.step("move occurrence 3 by 30 min with invitations") as notes:
        occurrence = item.occurrence(3)
        occurrence.refresh()
        notes["occurrence type"] = occurrence.type
        occurrence.start, occurrence.end = occurrence.start + HALF_HOUR, occurrence.end + HALF_HOUR
        occurrence.save(update_fields=["start", "end"], send_meeting_invitations=SEND)
    lab.wait("occurrence 3 moved in room", lambda: len(lab.room_copies(uid, *window(2, HALF_HOUR))) or None)
    with lab.step("cancel() the series (master)"):
        [master] = lab.bmp.fetch(ids=[item], only_fields=["changekey"])
        master.cancel()
    lab.wait(
        "series gone in room",
        lambda: True if not (lab.room_copies(uid, *window(0)) or lab.room_copies(uid, *window(2, HALF_HOUR))) else None,
    )


def conflict(lab: Lab) -> None:
    """A second meeting at the same time in the same room: what does the room answer?"""
    start = lab.slot()
    first, second = lab.item("conflict A", start), lab.item("conflict B", start)
    with lab.step("save A"):
        first.save(send_meeting_invitations=SEND)
    lab.wait("A answered", lambda: lab.answered(first))
    with lab.step("save B at the same time"):
        second.save(send_meeting_invitations=SEND)
    lab.wait("B answered", lambda: lab.answered(second))
    with lab.step("room copies at that time") as notes:
        notes["copies"] = [
            (copy.subject, copy.legacy_free_busy_status)
            for copy in lab.room.calendar.view(
                start=exchangelib.EWSDateTime.from_datetime(start),
                end=exchangelib.EWSDateTime.from_datetime(start + HALF_HOUR),
            ).only("subject", "legacy_free_busy_status", "is_cancelled")
            if lab.marker in (copy.subject or "") and not copy.is_cancelled
        ]
    lab.wait("both responses in BMP inbox", lambda: m if len(m := lab.inbox_messages()) >= 2 else None, timeout=60)
    with lab.step("cancel() A with the changekey from creation") as notes:
        try:
            first.cancel()
            notes["cancelled"] = True
        except exchangelib.errors.ErrorIrresolvableConflict as error:
            notes["error"] = type(error).__name__
    with lab.step("delete() A and B with cancellations, same stale changekeys") as notes:
        notes["results"] = [
            str(result)
            for result in lab.bmp.bulk_delete(
                ids=[first, second],
                delete_type=exchangelib.items.MOVE_TO_DELETED_ITEMS,
                send_meeting_cancellations=SEND,
            )
        ]
    lab.wait(
        "room has nothing of A and B",
        lambda: True if not list(lab.room.calendar.filter(subject__contains=lab.marker)) else None,
        interval=2,
    )


def read(lab: Lab) -> None:
    """Read-only: what it costs to list a week of room 209 and of BMP in different ways."""
    today = dtm.datetime.combine(dtm.datetime.now(MSK).date(), dtm.time.min, tzinfo=MSK)
    week = (today, today + dtm.timedelta(days=7))
    with lab.step("room: CalendarView of a week") as notes:
        notes["items"] = len(calendar_records(lab.room, *week))
    with lab.step("room: FindItem of the whole calendar (masters, only uid)") as notes:
        notes["items"] = len(list(lab.room.calendar.all().only("uid", "type")))
    with lab.step("room: free/busy of a week (GetUserAvailability)") as notes:
        [view] = lab.bmp.protocol.get_free_busy_info(
            accounts=[(lab.room_email, "Required", False)],
            start=exchangelib.EWSDateTime.from_datetime(week[0]),
            end=exchangelib.EWSDateTime.from_datetime(week[1]),
        )
        notes["events"] = len(view.calendar_events or [])
        notes["first"] = str((view.calendar_events or [None])[0])[:300]
    with lab.step("BMP: CalendarView of a week") as notes:
        notes["items"] = len(calendar_records(lab.bmp, *week))
    with lab.step("BMP: FindItem of all Auto items (current list_auto_bookings)") as notes:
        notes["items"] = len(
            list(
                lab.bmp.calendar.filter(
                    exchangelib.Q(categories__contains="Auto") | exchangelib.Q(subject__startswith="Auto: ")
                ).only("id", "start", "end", "subject")
            )
        )
    sample = next(
        iter(
            lab.bmp.calendar.view(
                start=exchangelib.EWSDateTime.from_datetime(week[0]), end=exchangelib.EWSDateTime.from_datetime(week[1])
            ).only("id")
        )
    )
    with lab.step("BMP: GetItem of one meeting, all fields"):
        list(lab.bmp.fetch(ids=[sample]))
    with lab.step("BMP: GetItem of one meeting, attendees only"):
        list(lab.bmp.fetch(ids=[sample], only_fields=["resources", "required_attendees"]))


def responses(lab: Lab) -> None:
    """Ways to learn the room's answer: a pull subscription, a streaming subscription, polling the item."""
    with lab.step("subscribe to pull and to streaming on BMP inbox"):
        pull, watermark = lab.bmp.inbox.subscribe_to_pull(event_types=["NewMailEvent"])
        streaming = lab.bmp.inbox.subscribe_to_streaming(event_types=["NewMailEvent"])
    start = lab.slot()
    item = lab.item("responses", start)
    with lab.step("save with invitations"):
        item.save(send_meeting_invitations=SEND)
    with lab.step("streaming: wait for the first new mail (one long request)") as notes:
        for notification in lab.bmp.inbox.get_streaming_events(
            streaming, connection_timeout=2, max_notifications_returned=1
        ):
            notes["events"] = [type(event).__name__ for event in notification.events]
            break
    with lab.step("pull: GetEvents once after the answer") as notes:
        events = [event for notification in lab.bmp.inbox.get_events(pull, watermark) for event in notification.events]
        notes["events"] = [type(event).__name__ for event in events]
    lab.wait("polling: response on organizer item", lambda: lab.answered(item))
    with lab.step("unsubscribe both"):
        lab.bmp.inbox.unsubscribe(pull)
        lab.bmp.inbox.unsubscribe(streaming)
    with lab.step("delete with cancellation"):
        item.delete(send_meeting_cancellations=SEND)


def repository(lab: Lab) -> None:
    """The BMP repository of room-booking end to end: create, replay, status, list, delete."""
    from src.room_booking.modules.bmp.repository import bmp_repository
    from src.room_booking.modules.bmp.schemas import BmpCreateRequest, BmpDeleteRequest
    from src.room_booking.modules.bookings.recurrence import Weekday, WeeklyUntilPattern

    start = lab.slot(count=2, weeks=2)
    series_start = start + HALF_HOUR
    requests = [
        BmpCreateRequest(
            operation_id=f"exp.{lab.marker.split()[-1]}.single",
            room_id="209",
            title=f"{lab.marker} single",
            start=start,
            end=start + HALF_HOUR,
            categories=["exp", "single"],
        ),
        BmpCreateRequest(
            operation_id=f"exp.{lab.marker.split()[-1]}.series",
            room_id="209",
            title=f"{lab.marker} series",
            start=series_start,
            end=series_start + HALF_HOUR,
            recurrence=WeeklyUntilPattern(
                weekday=Weekday(series_start.strftime("%A").lower()),
                start_date=series_start.date(),
                until_date=series_start.date() + dtm.timedelta(weeks=1),
            ),
        ),
    ]
    with lab.step("create single and series") as notes:
        created = bmp_repository.create(requests)
        notes["created"] = [result.model_dump(exclude={"uid"}) for result in created]
    ids = [str(result.booking_id) for result in created]
    with lab.step("create again: same operation ids") as notes:
        notes["again"] = [
            (result.existed, result.booking_id == booking_id)
            for result, booking_id in zip(bmp_repository.create(requests), ids, strict=True)
        ]

    def answered() -> list[str] | None:
        responses = [status.room_response for status in bmp_repository.status(ids)]
        return [str(r) for r in responses] if all(r in ("Accept", "Tentative", "Decline") for r in responses) else None

    lab.wait("status: room answered both", answered)
    window = (start - dtm.timedelta(days=1), start + dtm.timedelta(days=9))
    with lab.step("list") as notes:
        listed = [b for b in bmp_repository.list_bookings(*window) if b.booking_id in ids]
        notes["listed"] = [(b.title, b.operation_id, b.room_response, bool(b.recurrence), b.categories) for b in listed]
    with lab.step("delete first occurrence of the series") as notes:
        notes["deleted"] = [
            r.model_dump()
            for r in bmp_repository.delete([BmpDeleteRequest(booking_id=ids[1], occurrence_start=series_start)])
        ]
    lab.wait(
        "room: first occurrence of the series gone",
        lambda: True if not lab.room_copies(str(created[1].uid), series_start, series_start + HALF_HOUR) else None,
    )
    with lab.step("list: the series has a deleted occurrence") as notes:
        [series] = [b for b in bmp_repository.list_bookings(*window) if b.booking_id == ids[1]]
        notes["deleted_occurrences"] = series.deleted_occurrences
    with lab.step("delete single and series") as notes:
        notes["deleted"] = [r.deleted for r in bmp_repository.delete([BmpDeleteRequest(booking_id=i) for i in ids])]
    with lab.step("status after delete") as notes:
        notes["exists"] = [status.exists for status in bmp_repository.status(ids)]
    with lab.step("delete again: already gone") as notes:
        notes["deleted"] = [r.deleted for r in bmp_repository.delete([BmpDeleteRequest(booking_id=i) for i in ids])]


EXPERIMENTS = {
    "create": create,
    "bulk": bulk,
    "identity": identity,
    "update": update,
    "recurring": recurring,
    "conflict": conflict,
    "read": read,
    "responses": responses,
    "repository": repository,
}
