"""Shared setup of the EWS experiments: the BMP account, room 209, full traffic capture, timed steps.

Every experiment runs in `reports/experiments/<time>-<name>/`:

    ews/<capture>/      every EWS request and response (see src/room_booking/modules/bookings/ews_traffic.py)
    steps.jsonl         every step: label, seconds, EWS requests by operation, notes
    summary.md          the same as a table

Each EWS request is tagged with the step that sent it, so the traffic of one step can be read alone.
Everything an experiment creates has `EXP <name> <id>` in the subject and is cancelled at the end.
"""

import datetime as dtm
import json
import secrets
import time as tm
from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import exchangelib

from scripts.schedule_assistant.diagnose_outlook import calendar_records
from src.room_booking.modules.bookings.ews_traffic import capture_ews_traffic, ews_traffic_tag

MSK = ZoneInfo("Europe/Moscow")
ROOT = Path("reports/experiments")
ROOM_ID = "209"
SEND = exchangelib.items.SEND_TO_ALL_AND_SAVE_COPY


class VisibleFaultTolerance(exchangelib.FaultTolerance):
    """Waits out throttling (a throttled request was not executed) and says so, instead of a silent pause."""

    def back_off(self, seconds: float | None) -> None:
        print(f"!! Exchange throttles BMP: waiting {seconds or self.DEFAULT_BACKOFF} s before retrying", flush=True)
        super().back_off(seconds)


class Lab:
    def __init__(self, name: str, directory: Path) -> None:
        from src.room_booking.config import settings
        from src.room_booking.modules.rooms.repository import room_repository

        exchange = settings.exchange
        config = exchangelib.Configuration(
            service_endpoint=exchange.ews_endpoint,
            credentials=exchangelib.Credentials(exchange.bmp.username, exchange.bmp.password.get_secret_value()),
            auth_type=exchangelib.BASIC,
            version=exchangelib.Version(exchangelib.version.EXCHANGE_2016),
            # Throttling is visible in the traffic; the experiment waits it out instead of dying halfway.
            retry_policy=VisibleFaultTolerance(max_wait=900),
        )
        room = room_repository.get_by_id(ROOM_ID)
        if room is None:
            raise RuntimeError(f"Room {ROOM_ID} is not configured")
        self.directory = directory
        self.traffic = directory  # replaced by the capture directory in lab()
        self.marker = f"EXP {name} {secrets.token_hex(3)}"
        self.room_email = room.resource_email
        self.bmp = exchangelib.Account(
            exchange.bmp.username, autodiscover=False, access_type=exchangelib.DELEGATE, config=config
        )
        self.room = exchangelib.Account(
            self.room_email, autodiscover=False, access_type=exchangelib.DELEGATE, config=config
        )
        self.steps: list[dict[str, Any]] = []
        self._counter = 0

    # Recording

    @contextmanager
    def step(self, label: str) -> Generator[dict[str, Any]]:
        """Time a block; count the EWS requests it sent. Notes put into the yielded dict are saved too."""
        self._counter += 1
        tag = f"{self._counter:02d} {label}"
        notes: dict[str, Any] = {}
        token = ews_traffic_tag.set(tag)
        started = tm.monotonic()
        try:
            yield notes
        finally:
            seconds = round(tm.monotonic() - started, 2)
            ews_traffic_tag.reset(token)
            requests = self._requests(tag)
            record = {
                "step": tag,
                "seconds": seconds,
                "requests": sum(requests.values()),
                "operations": requests,
                **notes,
            }
            self.steps.append(record)
            with (self.directory / "steps.jsonl").open("a") as output:
                output.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            print(json.dumps(record, ensure_ascii=False, default=str), flush=True)

    def _requests(self, tag: str) -> dict[str, int]:
        counts: Counter[str] = Counter()
        for line in (self.traffic / "index.jsonl").read_text().splitlines():
            entry = json.loads(line)
            if entry["tag"] == tag:
                counts[entry["operation"] or "error"] += 1
        return dict(counts)

    def wait[T](
        self, label: str, check: Callable[[], T | None], *, timeout: float = 180, interval: float = 1
    ) -> T | None:
        """Poll `check` until it returns a value; the step records how long it took and how many polls."""
        with self.step(f"wait: {label}") as notes:
            deadline = tm.monotonic() + timeout
            polls = 0
            while True:
                polls += 1
                value = check()
                if value is not None or tm.monotonic() >= deadline:
                    notes.update(polls=polls, reached=value is not None, value=value)
                    return value
                tm.sleep(interval)

    # Outlook helpers

    def slot(self, minutes: int = 30, *, count: int = 1, weeks: int = 1) -> dtm.datetime:
        """Earliest start (30-minute grid, 07:00–22:00 MSK, from now + 30 min) when room 209 is free
        for `count` consecutive slots in each of `weeks` consecutive weeks."""
        not_before = dtm.datetime.now(MSK) + dtm.timedelta(minutes=30)
        length = dtm.timedelta(minutes=minutes * count)
        with self.step("find free slot") as notes:
            for day in range(7):
                date = not_before.date() + dtm.timedelta(days=day)
                busy = []
                for week in range(weeks):
                    start = dtm.datetime.combine(date + dtm.timedelta(weeks=week), dtm.time.min, tzinfo=MSK)
                    busy += [
                        (item.start - dtm.timedelta(weeks=week), item.end - dtm.timedelta(weeks=week))
                        for item in calendar_records(self.room, start, start + dtm.timedelta(days=1))
                        if not item.is_cancelled
                    ]
                candidate = dtm.datetime.combine(date, dtm.time(7), tzinfo=MSK)
                while candidate < not_before:
                    candidate += dtm.timedelta(minutes=30)
                while candidate + length <= dtm.datetime.combine(date, dtm.time(22), tzinfo=MSK):
                    if not any(start < candidate + length and end > candidate for start, end in busy):
                        notes["start"] = candidate
                        return candidate
                    candidate += dtm.timedelta(minutes=30)
        raise RuntimeError("Room 209 has no free slot in the next 7 days")

    def item(self, title: str, start: dtm.datetime, minutes: int = 30, **fields: Any) -> Any:
        """A meeting organized by BMP with room 209 as a resource, not yet saved.
        Typed as Any: exchangelib declares its fields as descriptors, not as their values."""
        return exchangelib.CalendarItem(
            account=self.bmp,
            folder=self.bmp.calendar,
            subject=f"{self.marker} {title}",
            start=exchangelib.EWSDateTime.from_datetime(start),
            end=exchangelib.EWSDateTime.from_datetime(start + dtm.timedelta(minutes=minutes)),
            location=f"Room {ROOM_ID}",
            resources=[exchangelib.Attendee(mailbox=exchangelib.Mailbox(email_address=self.room_email))],
            **fields,
        )

    def room_copies(self, uid: str, start: dtm.datetime, end: dtm.datetime) -> list[Any]:
        """Not-cancelled copies of a meeting in the room calendar at exactly this time."""
        window = exchangelib.EWSDateTime.from_datetime
        return [
            item
            for item in self.room.calendar.view(start=window(start), end=window(end)).only(
                "uid", "start", "end", "subject", "is_cancelled", "legacy_free_busy_status"
            )
            if item.uid == uid and item.start == start and item.end == end and not item.is_cancelled
        ]

    def room_responses(self, items: list[Any]) -> list[str | None]:
        """The room's response recorded on each organizer item: one GetItem with only the attendee fields."""
        responses = []
        for fetched in self.bmp.fetch(ids=items, only_fields=["resources", "required_attendees"]):
            if isinstance(fetched, Exception):
                responses.append(type(fetched).__name__)
                continue
            responses.append(
                next(
                    (
                        attendee.response_type
                        for attendee in [*(fetched.resources or []), *(fetched.required_attendees or [])]
                        if (attendee.mailbox.email_address or "").casefold() == self.room_email.casefold()
                    ),
                    None,
                )
            )
        return responses

    def answered(self, *items: Any) -> list[str] | None:
        """All responses once every item has one (Accept, Tentative or Decline)."""
        responses = self.room_responses(list(items))
        if all(response in ("Accept", "Tentative", "Decline") for response in responses):
            return [str(response) for response in responses]
        return None

    def uid(self, item: Any) -> str:
        """UID is not returned by CreateItem; one GetItem with only this field."""
        [fetched] = self.bmp.fetch(ids=[item], only_fields=["uid"])
        return fetched.uid

    def inbox_messages(self) -> list[dict[str, Any]]:
        """Messages of this experiment in the BMP inbox (room responses)."""
        return [
            {
                "item_class": message.item_class,
                "subject": message.subject,
                "sender": message.sender.email_address if message.sender else None,
                "received": message.datetime_received,
                "text": (message.text_body or "").strip()[:300],
            }
            for message in self.bmp.inbox.filter(subject__contains=self.marker)
        ]

    # Cleanup

    def cleanup(self) -> None:
        """Cancel every BMP calendar item of this experiment and wait until room 209 has none left."""
        with self.step("cleanup: cancel leftovers") as notes:
            items = list(self.bmp.calendar.filter(subject__contains=self.marker))
            for item in items:
                item.cancel()
            notes["cancelled"] = len(items)

        def room_clear() -> bool | None:
            return True if not list(self.room.calendar.filter(subject__contains=self.marker)) else None

        if not self.wait("cleanup: room has nothing of this experiment", room_clear, interval=3):
            raise RuntimeError(f"Room still has items with {self.marker!r}")


@contextmanager
def lab(name: str) -> Generator[Lab]:
    stamp = dtm.datetime.now(MSK).strftime("%Y%m%d-%H%M%S")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = ROOT / f"{stamp}-{name}"
    directory.mkdir(mode=0o700)
    # Settings first: loading them configures logging, which closes handlers added before (the capture's too).
    experiment = Lab(name, directory)
    with capture_ews_traffic(directory / "ews", "experiment") as traffic:
        experiment.traffic = traffic
        print(f"# {name}: {directory}, marker {experiment.marker!r}", flush=True)
        try:
            yield experiment
        finally:
            experiment.cleanup()
            write_summary(experiment, name)


def write_summary(experiment: Lab, name: str) -> None:
    lines = [
        f"# {name}",
        "",
        f"Marker: `{experiment.marker}`",
        "",
        "| Step | Seconds | Requests | Notes |",
        "| --- | --- | --- | --- |",
    ]
    for step in experiment.steps:
        operations = ", ".join(f"{operation} ×{count}" for operation, count in step["operations"].items())
        notes = {key: value for key, value in step.items() if key not in {"step", "seconds", "requests", "operations"}}
        note_text = json.dumps(notes, ensure_ascii=False, default=str) if notes else ""
        lines.append(f"| {step['step']} | {step['seconds']} | {step['requests']} ({operations}) | {note_text} |")
    (experiment.directory / "summary.md").write_text("\n".join(lines) + "\n")
