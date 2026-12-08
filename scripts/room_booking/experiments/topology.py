"""Replay calendar matching offline on an EWS capture; output aggregates, never meeting data."""

import argparse
import datetime as dtm
import time as tm
from dataclasses import replace
from pathlib import Path
from zoneinfo import ZoneInfo

import exchangelib
from lxml import etree  # ty: ignore[unresolved-import]

from src.room_booking.modules.bmp.repository import BmpRepository, room_and_response
from src.room_booking.modules.bookings.recurrence import recurrence_to_xml
from src.schedule_assistant.modules.bookings.client import BookingDTO, booking_as_dict
from src.schedule_assistant.modules.bookings.match import (
    auto_recurrence_fields,
    iter_booking_occurrences,
    strip_auto_booking_title_prefix,
)
from src.schedule_assistant.modules.bookings.review import build_review_index
from src.schedule_assistant.modules.issues.booking_slots import BookableSlot
from src.schedule_assistant.modules.issues.schemas import OccurrencePlacement, ScheduledMeeting

MSK = ZoneInfo("Europe/Moscow")
TNS = "http://schemas.microsoft.com/exchange/services/2006/types"


def decode(
    directory: Path, start: dtm.datetime, *, exceptions: bool = False
) -> tuple[list[BookingDTO], list[BookingDTO]]:
    """Use the real EWS deserializer without connecting to a server.

    Returns series masters active in the week after `start`: without exceptions, or with them when
    `exceptions` is set, and then also their edited occurrences as BMP lists them (in the master's room:
    the snapshot has no room for them, and shortening does not move them).
    """
    account = BmpRepository("http://127.0.0.1:1/EWS/Exchange.asmx", "stand@example.test", "not-real").account
    result: dict[str, BookingDTO] = {}
    edited: dict[str, list[BookingDTO]] = {}
    end = start + dtm.timedelta(days=7)
    for path in sorted(directory.glob("*-GetItem.response.xml")):
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        document = etree.parse(str(path), parser=parser)
        for element in document.findall(f".//{{{TNS}}}CalendarItem"):
            item = exchangelib.CalendarItem.from_xml(element, account=account)
            if not (item.id and item.start and item.end and item.recurrence):
                continue
            room, response = room_and_response(item)
            modified = item.modified_occurrences or []
            if room is None or exceptions != bool(modified or item.deleted_occurrences):
                continue
            booking = BookingDTO.model_validate(
                {
                    "title": item.subject,
                    "start": item.start,
                    "end": item.end,
                    "room_id": room.id,
                    "recurrence": recurrence_to_xml(item.recurrence, version=account.version),
                    "recurrence_complete": True,
                    "categories": item.categories,
                    "outlook_booking_id": item.id,
                    "uid": item.uid,
                    "can_cancel": not modified,
                    "room_response": response,
                    # As BMP lists a master: the original dates of edited occurrences count as deleted.
                    "deleted_occurrences": [
                        occurrence.start.astimezone(MSK).isoformat() for occurrence in item.deleted_occurrences or []
                    ]
                    + [occurrence.original_start.astimezone(MSK).isoformat() for occurrence in modified],
                }
            )
            if any(
                begin < end and start < finish for begin, finish in iter_booking_occurrences(booking_as_dict(booking))
            ):
                result[item.id] = booking
                edited[item.id] = [
                    booking.model_copy(
                        update={
                            "start_time": occurrence.start,
                            "end_time": occurrence.end,
                            "outlook_booking_id": occurrence.id,
                            "series_booking_id": item.id,
                            "occurrence_original_start": occurrence.original_start,
                            "recurrence": None,
                            "deleted_occurrences": [],
                            "can_cancel": False,
                        }
                    )
                    for occurrence in modified
                ]
    return list(result.values()), [occurrence for occurrences in edited.values() for occurrence in occurrences]


def make_slot(booking: BookingDTO, index: int) -> BookableSlot:
    recurrence = auto_recurrence_fields(booking.recurrence)
    if recurrence is None:
        raise ValueError("An unsupported recurrence reached the replay")
    start = booking.start_time.astimezone(MSK)
    end = booking.end_time.astimezone(MSK)
    title = strip_auto_booking_title_prefix(booking.title)
    return BookableSlot(
        meeting=ScheduledMeeting(
            course_name=title,
            component_tag="",
            placement=OccurrencePlacement(date=start.date()),
            start_time=start.time(),
            end_time=end.time(),
            room=booking.room_id,
        ),
        payload={
            "room_id": booking.room_id,
            "title": title,
            "categories": booking.categories,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "recurrence": {"kind": "weekly_until", **recurrence},
        },
        bookable=True,
        slot_id=str(index),
        component_id=str(index),
    )


def shift(
    slot: BookableSlot, *, days: int = 0, minutes: int = 0, room: str | None = None, trim: int = 0
) -> BookableSlot:
    recurrence = slot.payload["recurrence"]
    start = dtm.datetime.fromisoformat(slot.payload["start"]) + dtm.timedelta(days=days, minutes=minutes)
    end = dtm.datetime.fromisoformat(slot.payload["end"]) + dtm.timedelta(days=days, minutes=minutes)
    first = dtm.date.fromisoformat(recurrence["start_date"]) + dtm.timedelta(days=days)
    last = dtm.date.fromisoformat(recurrence["until_date"]) + dtm.timedelta(days=days - trim)
    return replace(
        slot,
        payload={
            **slot.payload,
            "room_id": room or slot.payload["room_id"],
            "start": start.isoformat(),
            "end": end.isoformat(),
            "recurrence": {
                **recurrence,
                "weekday": start.strftime("%A").lower(),
                "start_date": first.isoformat(),
                "until_date": last.isoformat(),
            },
        },
    )


def run(directory: Path, report: Path, window: dtm.datetime) -> None:
    bookings, _ = decode(directory, window)
    slots = [make_slot(booking, index) for index, booking in enumerate(bookings)]
    baseline = min(booking.start_time for booking in bookings) - dtm.timedelta(days=8)
    rooms = sorted({str(booking.room_id) for booking in bookings})
    swap = dict(zip(rooms, [*rooms[1:], rooms[0]], strict=True))
    shortened = [slot for slot in slots if len(iter_booking_occurrences(slot.payload)) >= 2]
    room_changed = [shift(slot, room=swap[slot.payload["room_id"]]) for slot in slots]
    tests: list[tuple[str, list[BookableSlot], dtm.datetime]] = [
        ("Без изменений", slots, baseline),
        ("Сокращение на 7 дней", [shift(slot, trim=7) for slot in shortened], window),
        ("Массовый перенос аудитории до семестра", room_changed, baseline),
        ("Массовый перенос аудитории в действующей серии", room_changed, window),
        ("Массовый перенос дня и времени до семестра", [shift(slot, days=1, minutes=15) for slot in slots], baseline),
    ]
    lines = [
        f"\n### {dtm.datetime.now(MSK):%H:%M} MSK — локальный повтор топологии реального календаря\n",
        (
            f"Из SOAP снимка восстановлено {len(slots)} подходящих реальных недельных серий без исключений. "
            "Сконструированные ниже изменения не являются изменениями настоящего расписания; новых запросов в Exchange нет.\n"
        ),
        "| Сценарий | Целей | Есть предложение | Действий | Целей со смешанной или чужой идентичностью в предложении | Время |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for title, targets, now in tests:
        start = tm.monotonic()
        index = build_review_index(targets, auto_bookings=bookings, existing_bookings=[], now=now)
        proposed = {item.review.slot_id for item in index.updates.values()}
        wrong = {
            item.review.slot_id
            for item in index.updates.values()
            if item.request.booking_id != bookings[int(item.review.slot_id)].outlook_booking_id
        }
        lines.append(
            f"| {title} | {len(targets)} | {len(proposed)} | {len(index.updates)} | {len(wrong)} | {tm.monotonic() - start:.3f} с |"
        )
    lines.append(shorten_with_exceptions(directory, window))
    result = "\n".join(lines) + "\n"
    print(result)
    with report.open("a", encoding="utf-8") as file:
        file.write(result)


def shorten_with_exceptions(directory: Path, window: dtm.datetime) -> str:
    """Shorten real series with edited or deleted dates by 7 days; only their own masters may be updated."""
    masters, edited = decode(directory, window, exceptions=True)
    slots = [make_slot(booking, index) for index, booking in enumerate(masters)]
    targets = [shift(slot, trim=7) for slot in slots if len(iter_booking_occurrences(slot.payload)) >= 2]
    start = tm.monotonic()
    index = build_review_index(targets, auto_bookings=[*masters, *edited], existing_bookings=[], now=window)
    shortened = [
        plan
        for plan in index.updates.values()
        if plan.request.occurrence_start is None and plan.request.recurrence is not None and not plan.added_times
    ]
    wrong = [
        plan
        for plan in index.updates.values()
        if plan.request.booking_id != masters[int(plan.review.slot_id)].outlook_booking_id
    ]
    removed = sum(len(plan.old_times - plan.times) for plan in shortened)
    return (
        f"| Сокращение на 7 дней, серии с исключениями ({len(masters)} серий, {len(edited)} изменённых экземпляров) "
        f"| {len(targets)} | {len({plan.review.slot_id for plan in index.updates.values()})} | {len(index.updates)} "
        f"| {len(wrong)} | {tm.monotonic() - start:.3f} с |\n\n"
        f"Серии с исключениями: {len(shortened)} предложений только сократить серию, {removed} удаляемых экземпляров "
        "в хвосте; остальные даты и изменённые экземпляры не переписываются.\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--window-start", type=dtm.date.fromisoformat, required=True)
    args = parser.parse_args()
    run(args.capture, args.report, dtm.datetime.combine(args.window_start, dtm.time.min, tzinfo=MSK))


if __name__ == "__main__":
    main()
