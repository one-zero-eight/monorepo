import datetime as dtm

import pytest

from src.schedule_assistant.modules.bookings.client import BookingDTO
from src.schedule_assistant.modules.bookings.match import (
    BookingMatcher,
    iter_booking_occurrences,
    iter_payload_occurrences,
)
from src.schedule_assistant.modules.bookings.review import (
    build_review_index,
    collect_booking_payloads,
    split_payloads_around_conflicts,
)
from src.schedule_assistant.modules.issues.booking_slots import build_bookable_slots
from src.schedule_assistant.modules.schedule_config.schemas import CoursesConfig, SectionsConfig, TermConfig
from tests.schedule_assistant.terms import make_term


def payload() -> dict:
    return {
        "room_id": "209",
        "title": "Algebra (lab, B26-MFAI-03)",
        "start": "2026-09-11T12:40:00+03:00",
        "end": "2026-09-11T14:10:00+03:00",
        "categories": ["core", "B26-MFAI-03", "Algebra"],
        "recurrence": {"weekday": "friday", "start_date": "2026-09-11", "until_date": "2026-09-25"},
    }


def booking(**changes) -> dict:
    data = {
        **payload(),
        "title": "Auto: Algebra (lab, B26-MFAI-03)",
        "uid": "series-1",
        "organizer_mailbox": "organizer@example.com",
        "outlook_booking_id": "master-1",
        "room_response": "Tentative",
        "recurrence_complete": True,
    }
    data.update(changes)
    return data


def test_single_occurrence_does_not_cover_whole_series() -> None:
    own = booking(recurrence=None)
    result = BookingMatcher([own]).coverage(payload())
    assert {start.date().isoformat() for start, _ in result.covered} == {"2026-09-11"}
    assert {start.date().isoformat() for start, _ in result.missing} == {"2026-09-18", "2026-09-25"}
    assert not result.complete


def test_interval_start_and_exceptions_change_exact_coverage() -> None:
    own = booking(recurrence={**payload()["recurrence"], "interval": 2})
    assert {start.day for start, _ in BookingMatcher([own]).coverage(payload()).missing} == {18}
    own = booking(
        deleted_occurrences=["2026-09-18T12:40:00+03:00"],
        modified_occurrences=[
            {
                "original_start": "2026-09-25T12:40:00+03:00",
                "start": "2026-09-26T14:20:00+03:00",
                "end": "2026-09-26T15:50:00+03:00",
            }
        ],
    )
    assert {start.day for start, _ in BookingMatcher([own]).coverage(payload()).missing} == {18, 25}
    assert {start.day for start, _ in iter_booking_occurrences(own)} == {11, 26}
    late = booking(recurrence={**payload()["recurrence"], "start_date": "2026-09-18"})
    assert not BookingMatcher([late]).coverage(payload()).complete


def test_xml_interval_and_incomplete_recurrence_are_not_assumed_weekly() -> None:
    own = booking(
        recurrence=(
            "<t:WeeklyRecurrence><t:Interval>2</t:Interval><t:DaysOfWeek>Friday</t:DaysOfWeek></t:WeeklyRecurrence>"
            "<t:StartDate>2026-09-11</t:StartDate><t:EndDate>2026-09-25</t:EndDate>"
        )
    )
    assert {start.day for start, _ in iter_booking_occurrences(own)} == {11, 25}
    own["recurrence_complete"] = False
    result = BookingMatcher([own]).coverage(payload())
    assert result.uncertain
    assert not result.covered


def test_same_course_conflict_requires_uid_not_title_or_time() -> None:
    own = booking()
    other = booking(uid="other-series", outlook_booking_id="other-master", recurrence=None)
    room_copy = booking(title="Organizer name", recurrence=None, outlook_booking_id="room-copy")
    matcher = BookingMatcher([own], [other, room_copy])
    [(_, _, conflicts)] = matcher.conflicts(payload(), matcher.coverage(payload()))
    assert conflicts == [other]

    room_copy["organizer_mailbox"] = "different@example.com"
    matcher = BookingMatcher([own], [room_copy])
    [(_, _, conflicts)] = matcher.conflicts(payload(), matcher.coverage(payload()))
    assert conflicts == [room_copy]


def free_busy(**changes) -> dict:
    return {
        "source": "free_busy",
        "title": booking()["title"],
        "room_id": "209",
        "start": payload()["start"],
        "end": payload()["end"],
        "busy_type": "Tentative",
        **changes,
    }


@pytest.mark.parametrize("response", ["Unknown", "Decline", "NoResponseReceived", None])
def test_unconfirmed_organizer_cannot_hide_free_busy(response) -> None:
    busy = free_busy()
    matcher = BookingMatcher([booking(room_response=response)], [busy])
    assert matcher.conflicts(payload(), matcher.coverage(payload()))[0][2] == [busy]


@pytest.mark.parametrize(
    "changes",
    [
        {"source": "room"},
        {"uid": "another-series"},
        {"operation_id": "another-operation"},
        {"organizer_mailbox": "another@example.org"},
        {"outlook_booking_id": "another-item"},
        {"title": "Auto: Algebra (lab, B26-MFAI-04)"},
        {"title": "Algebra (lab, B26-MFAI-03)"},
        {"end": "2026-09-11T14:00:00+03:00"},
    ],
)
def test_free_busy_requires_an_exact_unidentified_auto_occurrence(changes) -> None:
    other = free_busy(**changes)
    matcher = BookingMatcher([booking()], [other])
    assert matcher.conflicts(payload(), matcher.coverage(payload()))[0][2] == [other]


def test_free_busy_does_not_cover_deleted_dates_or_hide_duplicates() -> None:
    own = booking(deleted_occurrences=["2026-09-18"])
    deleted = free_busy(start="2026-09-18T12:40:00+03:00", end="2026-09-18T14:10:00+03:00")
    matcher = BookingMatcher([own], [free_busy(), deleted])
    [(_, _, conflicts)] = matcher.conflicts(payload(), matcher.coverage(payload()))
    assert conflicts == [deleted]
    matcher = BookingMatcher([own], [free_busy(), free_busy()])
    assert matcher.conflicts(payload(), matcher.coverage(payload()))


def test_free_busy_requires_one_complete_organizer_and_keeps_other_overlaps() -> None:
    busy = free_busy()
    for organizers in ([], [booking(recurrence_complete=False)], [booking(), booking(uid="second")]):
        matcher = BookingMatcher(organizers, [busy])
        assert matcher.conflicts(payload(), matcher.coverage(payload()))[0][2] == [busy]

    other = free_busy(title="Other event", start="2026-09-11T13:00:00+03:00")
    matcher = BookingMatcher([booking()], [busy, other])
    assert matcher.conflicts(payload(), matcher.coverage(payload()))[0][2] == [other]


def test_excess_tail_is_reported_even_when_requested_dates_are_covered() -> None:
    own = booking(recurrence={**payload()["recurrence"], "until_date": "2026-12-25"}, can_cancel=True)
    matcher = BookingMatcher([own])
    coverage = matcher.coverage(payload())
    assert coverage.complete
    assert matcher.extra_bookings([coverage]) == [("id:organizer@example.com:master-1", own, False)]


def test_series_can_cover_separate_slots_without_becoming_extra() -> None:
    matcher = BookingMatcher([booking()])
    slots = [
        {
            **payload(),
            "recurrence": None,
            "start": f"2026-09-{day}T12:40:00+03:00",
            "end": f"2026-09-{day}T14:10:00+03:00",
        }
        for day in (11, 18, 25)
    ]
    coverages = [matcher.coverage(slot) for slot in slots]
    assert all(coverage.complete for coverage in coverages)
    assert matcher.extra_bookings(coverages) == []


def test_unsupported_series_is_never_cancellable_from_review() -> None:
    own = booking(recurrence="<t:MonthlyRecurrence/>", can_cancel=True)
    matcher = BookingMatcher([own])
    coverage = matcher.coverage(payload())
    assert coverage.uncertain
    assert matcher.extra_bookings([coverage]) == [("id:organizer@example.com:master-1", own, False)]


def test_extra_occurrence_of_own_room_copy_can_still_conflict() -> None:
    own = booking(recurrence={**payload()["recurrence"], "until_date": "2026-09-11"})
    room_series = booking()
    matcher = BookingMatcher([own], [room_series])
    coverage = matcher.coverage(payload())
    assert {start.day for start, _ in coverage.covered} == {11}
    conflicts = matcher.conflicts(payload(), coverage)
    assert [start.day for start, _, _ in conflicts] == [18, 25]


def zubkova_slots():
    sections = SectionsConfig.model_validate(
        {
            "sections": [
                {
                    "code": "core",
                    "name": "Core",
                    "programs": [{"code": "Y1", "name": "Y1", "groups": [f"B26-MFAI-0{i}" for i in range(1, 6)]}],
                }
            ]
        }
    )
    term = make_term("Fall", TermConfig.DateRange(start_date=dtm.date(2026, 9, 11), end_date=dtm.date(2026, 9, 25)))
    sessions = []
    for group, start, end in [
        (3, "12:40", "14:10"),
        (1, "14:20", "15:50"),
        (5, "16:00", "17:30"),
        (4, "17:40", "19:10"),
    ]:
        sessions.append(
            {
                "audience": [f"B26-MFAI-0{group}"],
                "weekly_pattern": [
                    {
                        "weekday": "FRIDAY",
                        "start_time": start,
                        "end_time": end,
                        "room": "209",
                        "instructor": "Svetlana Zubkova",
                    }
                ],
            }
        )
    courses = CoursesConfig.model_validate(
        {
            "courses": [
                {
                    "name": "Algebra",
                    "section_code": "core",
                    "components": [
                        {
                            "tag": "lab",
                            "audience": [],
                            "sessions": sessions,
                        }
                    ],
                }
            ]
        }
    )
    return build_bookable_slots(courses, sections, term, {"209"})


def as_dto(data: dict) -> BookingDTO:
    recurrence = data["recurrence"]
    return BookingDTO.model_validate(
        {
            **data,
            "recurrence": (
                f"<t:WeeklyRecurrence><t:DaysOfWeek>{recurrence['weekday'].title()}</t:DaysOfWeek></t:WeeklyRecurrence>"
                f"<t:StartDate>{recurrence['start_date']}</t:StartDate><t:EndDate>{recurrence['until_date']}</t:EndDate>"
            ),
        }
    )


@pytest.mark.parametrize(
    ("response", "busy_type", "kind"), [("Accept", "Busy", "booked"), ("Tentative", "Tentative", "pending_approval")]
)
def test_review_does_not_conflict_with_own_free_busy_series(response, busy_type, kind) -> None:
    slot = zubkova_slots()[0]
    own = as_dto({**booking(**slot.payload, room_response=response), "title": f"Auto: {slot.payload['title']}"})
    busy = [
        BookingDTO.model_validate(free_busy(title=own.title, start=start, end=end, busy_type=busy_type))
        for start, end in iter_payload_occurrences(slot.payload)
    ]
    index = build_review_index([slot], auto_bookings=[own], existing_bookings=busy)
    row = index.tree.programs[0].courses[0].components[0].slots[0]
    assert row.review_kind == kind
    assert not row.conflicts
    assert not collect_booking_payloads(index, [slot.slot_id], {})


def test_zubkova_209_four_slots_only_first_last_pending() -> None:
    slots = zubkova_slots()
    auto = [
        as_dto(
            booking(
                **{
                    **slot.payload,
                    "title": f"Auto: {slot.payload['title']}",
                    "outlook_booking_id": f"master-{i}",
                    "uid": f"uid-{i}",
                }
            )
        )
        for i, slot in enumerate(slots)
        if i in {0, 3}
    ]
    index = build_review_index(slots, auto_bookings=auto, existing_bookings=[])
    rows = [
        row
        for program in index.tree.programs
        for course in program.courses
        for component in course.components
        for row in component.slots
    ]
    by_time = {row.start_time: row for row in rows}
    assert by_time["12:40:00"].review_kind == "pending_approval"
    assert by_time["17:40:00"].review_kind == "pending_approval"
    for clock in ("14:20:00", "16:00:00"):
        assert by_time[clock].review_kind == "ready"
        assert by_time[clock].missing_dates == ["2026-09-11", "2026-09-18", "2026-09-25"]
    submitted = collect_booking_payloads(index, [slot.slot_id for slot in slots], {})
    assert [dtm.datetime.fromisoformat(item["start"]).strftime("%H:%M") for item in submitted] == ["14:20", "16:00"]


@pytest.mark.parametrize(
    ("response", "kind"),
    [("Accept", "booked"), ("Tentative", "pending_approval"), ("Unknown", "unknown"), ("Decline", "declined")],
)
def test_review_kind_follows_room_response(response, kind) -> None:
    slot = zubkova_slots()[0]
    own = as_dto(booking(**slot.payload, room_response=response))
    index = build_review_index([slot], auto_bookings=[own], existing_bookings=[])
    row = index.tree.programs[0].courses[0].components[0].slots[0]
    assert row.review_kind == kind
    assert row.covered_dates == row.occurrence_dates
    assert not collect_booking_payloads(index, [slot.slot_id], {})


def test_review_deleted_instance_is_missing_and_cannot_resubmit_master() -> None:
    slot = zubkova_slots()[0]
    own = as_dto(booking(**slot.payload, room_response="Accept", deleted_occurrences=["2026-09-18"]))
    index = build_review_index([slot], auto_bookings=[own], existing_bookings=[])
    row = index.tree.programs[0].courses[0].components[0].slots[0]
    assert row.review_kind == "unknown"
    assert row.covered_dates == ["2026-09-11", "2026-09-25"]
    assert row.missing_dates == ["2026-09-18"]
    assert not collect_booking_payloads(index, [slot.slot_id], {})


def test_missing_master_exception_metadata_is_unknown() -> None:
    slot = zubkova_slots()[0]
    data = booking(**slot.payload, room_response="Accept")
    data.pop("recurrence_complete")
    index = build_review_index([slot], auto_bookings=[as_dto(data)], existing_bookings=[])
    row = index.tree.programs[0].courses[0].components[0].slots[0]
    assert row.review_kind == "unknown"
    assert row.missing_dates == row.occurrence_dates


def test_excess_series_retaining_teaching_dates_cannot_cancel_master() -> None:
    slot = zubkova_slots()[0]
    data = booking(**slot.payload, can_cancel=True)
    data["recurrence"] = {**data["recurrence"], "until_date": "2026-10-02"}
    index = build_review_index([slot], auto_bookings=[as_dto(data)], existing_bookings=[])
    [extra] = index.tree.extra_auto_bookings
    assert extra.can_cancel is False


def test_split_preserves_biweekly_anchor_and_exact_exception_dates() -> None:
    slot = zubkova_slots()[0]
    slot.payload["recurrence"]["interval"] = 2
    slot.payload["recurrence"]["until_date"] = "2026-10-23"
    original = iter_payload_occurrences(slot.payload)
    conflict = original[1]
    split = split_payloads_around_conflicts(slot, [(conflict[0], conflict[1], [])])
    actual = {occurrence for part in split for occurrence in iter_payload_occurrences(part)}
    assert actual == set(original) - {conflict}
