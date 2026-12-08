"""Scenarios of the booking stand. Each one writes, checks the result in Outlook, and removes its bookings."""

import asyncio
import datetime as dtm
import time as tm
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from scripts.room_booking.stand.browser import Viewer
from scripts.room_booking.stand.driver import Driver, Scope
from scripts.room_booking.stand.exchange import (
    AUTO_SUBJECT_PREFIX,
    Snapshot,
    StandExchange,
    in_thread,
)
from scripts.room_booking.stand.run import MSK, PlannedBooking, Run
from src.room_booking.modules.bookings.ews_traffic import ews_traffic_tag

POLL_INTERVAL_S = 5
CHECK_CAPTIONS = {
    "created": "создана",
    "single_copy_after_replay": "после повторной отправки по-прежнему одна копия",
    "occurrence_cancelled": "это занятие серии отменено",
    "sibling_kept": "соседнее занятие серии осталось",
    "series_cancelled": "серия отменена",
    "cancelled": "отменена",
    "cleanup": "уборка: ничего не осталось",
}


async def view(run: Run, call: Awaitable[None]) -> None:
    """The windows only display; a display failure is recorded and the scenario goes on."""
    try:
        await call
    except Exception as error:  # noqa: BLE001 — e.g. a window closed by hand or a slow OWA
        run.event("viewer_error", error_type=type(error).__name__, error=str(error))


@dataclass
class Options:
    slot: dtm.timedelta
    "Length of one booking"
    count: int
    "Bookings in bulk scenarios"
    timeout_s: int
    "How long to wait for Outlook to reach an expected state"
    room_responses: frozenset[str]
    "Room responses that count as booked, e.g. Accept and Tentative (awaiting a delegate)"
    not_before: dtm.datetime


class Verifier:
    """Checks Outlook state and cleans up. Never writes through the code under test."""

    def __init__(
        self,
        run: Run,
        exchange: StandExchange,
        timeout_s: int,
        room_responses: frozenset[str],
        viewer: Viewer,
    ) -> None:
        self.run = run
        self.exchange = exchange
        self.timeout_s = timeout_s
        self.room_responses = room_responses
        self.viewer = viewer

    # Checks in Outlook

    async def expect(
        self,
        booking: PlannedBooking,
        *,
        present: bool,
        occurrence: int = 0,
        label: str,
    ) -> Snapshot:
        """Poll the organizer, room and observer calendars until they show the expected state."""
        start, end = booking.window(occurrence)
        deadline = tm.monotonic() + self.timeout_s
        attempt = 0
        previous: Snapshot | None = None
        while True:
            attempt += 1
            snapshot = await in_thread(f"verify:{label}", self.exchange.snapshot, booking, start, end)
            if present and snapshot.room_response == "Decline":
                raise AssertionError(f"{label}: the room declined {booking.key}")
            if present:
                reached = (
                    snapshot.organizer == 1
                    and snapshot.room == 1
                    and snapshot.room_response in self.room_responses
                    and snapshot.organizer_subjects == [f"{AUTO_SUBJECT_PREFIX}{booking.title}"]
                    and snapshot.observer in (None, 1)
                )
            else:
                reached = snapshot.organizer == 0 and snapshot.room == 0 and snapshot.observer in (None, 0)
            self.run.event(
                "observed",
                echo=reached or snapshot != previous,
                label=label,
                key=booking.key,
                start=start,
                expected="present" if present else "absent",
                reached=reached,
                attempt=attempt,
                **snapshot.model_dump(),
            )
            if reached:
                await view(
                    self.run, self.viewer.show(check_caption(label, booking, start, end, snapshot), booking, start)
                )
                return snapshot
            previous = snapshot
            if tm.monotonic() >= deadline:
                raise AssertionError(
                    f"{label}: {booking.key} at {start:%Y-%m-%d %H:%M} did not become {'present' if present else 'absent'}"
                )
            await asyncio.sleep(POLL_INTERVAL_S)

    # Cleanup

    async def cleanup(self) -> bool:
        """Cancel whatever is left directly through EWS and verify that nothing remains anywhere."""
        complete = True
        for booking in self.run.state.bookings:
            if not booking.creation_started or booking.cleaned:
                continue
            try:
                sent = await in_thread("cleanup", self.exchange.cancel_leftover, self.run, booking)
                self.run.save()
                self.run.event("cleanup_cancel_sent" if sent else "cleanup_nothing_to_cancel", key=booking.key)
                if booking.uid is not None:
                    for occurrence in range(booking.occurrences):
                        await self.expect(booking, present=False, occurrence=occurrence, label="cleanup")
                if await in_thread("cleanup", self.exchange.organizer_items, booking):
                    raise AssertionError(f"{booking.key}: organizer item remains")
                booking.cleaned = True
                self.run.save()
            except Exception as error:  # noqa: BLE001 — every booking gets its own cleanup attempt
                complete = False
                self.run.event("cleanup_blocked", key=booking.key, error_type=type(error).__name__, error=str(error))
        removed = await in_thread("cleanup", self.exchange.remove_observer_copies, self.run)
        if removed:
            self.run.event("observer_copies_removed", count=removed)
        return complete


class Stand:
    def __init__(self, run: Run, exchange: StandExchange, driver: Driver, options: Options, viewer: Viewer) -> None:
        self.run = run
        self.exchange = exchange
        self.driver = driver
        self.options = options
        self.viewer = viewer
        self.verifier = Verifier(run, exchange, options.timeout_s, options.room_responses, viewer)
        self.expect = self.verifier.expect

    async def announce(self, text: str) -> None:
        await view(self.run, self.viewer.announce(text))

    # Planning

    async def plan(self, count: int, *, occurrences: int = 1) -> list[PlannedBooking]:
        """`count` consecutive bookings in a free window."""
        slot = self.options.slot
        start = await in_thread(
            "find-window", self.exchange.find_window, self.options.not_before, slot * count, occurrences
        )
        bookings = []
        for index in range(count):
            number = len(self.run.state.bookings) + 1
            operation_id = f"booking-stand.{self.run.state.run_id}.{number}"
            booking = PlannedBooking(
                key=f"b{number}",
                operation_id=operation_id,
                title=f"{self.run.state.marker} #{number} {operation_id}",
                start=start + slot * index,
                end=start + slot * (index + 1),
                occurrences=occurrences,
            )
            self.run.state.bookings.append(booking)
            bookings.append(booking)
        self.run.save()
        await self.announce(
            f"План: {len(bookings)} брон. в аудитории {self.exchange.room.id}, "
            f"{bookings[0].start:%d.%m %H:%M}–{bookings[-1].end:%H:%M}"
            + (f", {occurrences} недели подряд" if occurrences > 1 else "")
        )
        self.run.event(
            "planned",
            bookings=[
                {"key": b.key, "start": b.start, "end": b.end, "occurrences": b.occurrences, "title": b.title}
                for b in bookings
            ],
        )
        return bookings

    # Writes through the driver

    async def create(self, bookings: list[PlannedBooking], *, label: str = "create") -> None:
        own = {booking.uid for booking in bookings if booking.uid}
        for booking in bookings:
            for occurrence in range(booking.occurrences):
                conflicts = await in_thread("precheck", self.exchange.room_conflicts, *booking.window(occurrence), own)
                if conflicts:
                    raise AssertionError(f"{booking.key}: the room became busy: {conflicts}")
            booking.creation_started = True
        self.run.save()
        keys = ", ".join(booking.key for booking in bookings)
        await self.announce(
            f"Повторно отправляем ту же операцию: {keys}" if label == "replay" else f"Создаём одним пакетом: {keys}"
        )
        self.run.event(f"{label}_intent", keys=[booking.key for booking in bookings])
        started = tm.monotonic()
        token = ews_traffic_tag.set(f"driver:{label}")
        try:
            outcomes = await self.driver.create(bookings)
        finally:
            ews_traffic_tag.reset(token)
        for booking, outcome in zip(bookings, outcomes, strict=True):
            booking.uid = outcome.uid or booking.uid
            booking.outlook_booking_id = outcome.outlook_booking_id or booking.outlook_booking_id
            self.run.event(
                f"{label}_result",
                key=booking.key,
                seconds=round(tm.monotonic() - started, 1),
                **outcome.model_dump(exclude={"uid", "outlook_booking_id"}),
                uid_known=booking.uid is not None,
            )
        self.run.save()
        failed = {
            booking.key: outcome.error for booking, outcome in zip(bookings, outcomes, strict=True) if outcome.error
        }
        if failed:
            raise AssertionError(f"{label} failed: {failed}")
        if any(booking.uid is None or booking.outlook_booking_id is None for booking in bookings):
            raise AssertionError(f"{label}: Outlook identity is missing")

    async def cancel(self, booking: PlannedBooking, *, scope: Scope, occurrence: int = 0) -> None:
        await self.announce(
            f"Отменяем {booking.key}: " + ("всю серию" if scope == "series" else f"занятие {occurrence + 1}")
        )
        self.run.event("cancel_intent", key=booking.key, scope=scope, occurrence=occurrence)
        token = ews_traffic_tag.set(f"driver:cancel-{scope}")
        try:
            outcome = await self.driver.cancel(booking, scope, occurrence)
        finally:
            ews_traffic_tag.reset(token)
        self.run.event("cancel_result", key=booking.key, **outcome.model_dump(mode="json"))
        if not outcome.deleted:
            raise AssertionError(f"{booking.key}: not cancelled: {outcome.error}")


async def single(stand: Stand) -> None:
    """Create one booking, check it, cancel it, check that it is gone."""
    [booking] = await stand.plan(1)
    await stand.create([booking])
    await stand.expect(booking, present=True, label="created")
    await stand.cancel(booking, scope="series")
    await stand.expect(booking, present=False, label="cancelled")


async def replay(stand: Stand) -> None:
    """Sending the same operation again must return the same booking, not a second one."""
    [booking] = await stand.plan(1)
    await stand.create([booking])
    await stand.expect(booking, present=True, label="created")
    identity = (booking.uid, booking.outlook_booking_id)
    await stand.create([booking], label="replay")
    if (booking.uid, booking.outlook_booking_id) != identity:
        raise AssertionError("Replay changed the Outlook identity")
    await stand.expect(booking, present=True, label="single_copy_after_replay")
    await stand.cancel(booking, scope="series")
    await stand.expect(booking, present=False, label="cancelled")


async def recurring(stand: Stand) -> None:
    """Weekly booking of two occurrences: cancel one occurrence, then the series."""
    [booking] = await stand.plan(1, occurrences=2)
    await stand.create([booking])
    for occurrence in range(2):
        await stand.expect(booking, present=True, occurrence=occurrence, label="created")
    await stand.cancel(booking, scope="occurrence", occurrence=0)
    await stand.expect(booking, present=False, occurrence=0, label="occurrence_cancelled")
    await stand.expect(booking, present=True, occurrence=1, label="sibling_kept")
    await stand.cancel(booking, scope="series", occurrence=1)
    await stand.expect(booking, present=False, occurrence=1, label="series_cancelled")


async def bulk(stand: Stand) -> None:
    """Create several bookings in one batch, then cancel them one by one, as Schedule Assistant does."""
    bookings = await stand.plan(stand.options.count)
    await stand.create(bookings)
    for booking in bookings:
        await stand.expect(booking, present=True, label="created")
    for booking in bookings:
        await stand.cancel(booking, scope="series")
    for booking in bookings:
        await stand.expect(booking, present=False, label="cancelled")


async def bulk_delete(stand: Stand) -> None:
    """Create several bookings in one batch and cancel them with one bulk DeleteItem."""
    bookings = await stand.plan(stand.options.count)
    await stand.create(bookings)
    for booking in bookings:
        await stand.expect(booking, present=True, label="created")
    await stand.announce(f"Удаляем все {len(bookings)} брони одним запросом DeleteItem")
    token = ews_traffic_tag.set("driver:bulk-delete")
    try:
        result = await stand.driver.bulk_delete(bookings)
    finally:
        ews_traffic_tag.reset(token)
    stand.run.event("bulk_delete_result", results=[item.model_dump(mode="json") for item in result])
    failed = {item.booking_id: item.error for item in result if not item.deleted}
    if failed:
        raise AssertionError(f"Bulk delete failed: {failed}")
    for booking in bookings:
        await stand.expect(booking, present=False, label="cancelled")


SCENARIOS: dict[str, Callable[[Stand], Awaitable[None]]] = {
    "single": single,
    "replay": replay,
    "recurring": recurring,
    "bulk": bulk,
    "bulk-delete": bulk_delete,
}
SCENARIO_TITLES = {
    "single": "одна бронь: создать, проверить, отменить",
    "replay": "повторная отправка той же операции не создаёт вторую бронь",
    "recurring": "еженедельная серия: отменить одно занятие, потом всю серию",
    "bulk": "пакет броней, отмена по одной",
    "bulk-delete": "пакет броней, удаление одним запросом",
}


def check_caption(
    label: str, booking: PlannedBooking, start: dtm.datetime, end: dtm.datetime, snapshot: Snapshot
) -> str:
    start, end = start.astimezone(MSK), end.astimezone(MSK)
    facts = f"организатор {snapshot.organizer}, аудитория {snapshot.room}"
    if snapshot.room_response:
        facts += f", ответ аудитории {snapshot.room_response}"
    if snapshot.observer is not None:
        facts += f", наблюдатель {snapshot.observer}"
    return (
        f"{booking.key} {start:%d.%m %H:%M}–{end:%H:%M}: {CHECK_CAPTIONS.get(label, label)}. Проверено по EWS: {facts}"
    )


def default_not_before() -> dtm.datetime:
    return dtm.datetime.now(MSK) + dtm.timedelta(minutes=30)
