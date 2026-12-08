from src.schedule_assistant.modules.bookings.match import BookingMatcher


def _payload() -> dict:
    return {
        "room_id": "107",
        "title": "Algorithms (lec)",
        "start": "2026-06-08T14:20:00+03:00",
        "end": "2026-06-08T15:50:00+03:00",
        "categories": ["core", "BS_Y1", "Algorithms"],
    }


def test_booking_matches_payload_by_auto_title() -> None:
    payload = _payload()
    booking = {
        "room_id": "107",
        "title": "Schedule Assistant IU Auto: Algorithms (lec)",
        "start": "2026-06-08T14:20:00+03:00",
        "end": "2026-06-08T15:50:00+03:00",
        "categories": ["Auto"],
    }
    assert BookingMatcher([booking]).coverage(payload).complete
    assert not BookingMatcher([{**booking, "title": "Auto: Other course (lec)"}]).coverage(payload).complete


def test_booking_matches_payload_by_categories_and_time() -> None:
    payload = _payload()
    booking = {
        "room_id": "107",
        "title": "Different title",
        "start": "2026-06-08T14:20:00+03:00",
        "end": "2026-06-08T15:50:00+03:00",
        "categories": ["Auto", "core", "BS_Y1", "Algorithms"],
        "recurrence": None,
    }
    assert BookingMatcher([booking]).coverage(payload).complete


def test_room_title_without_stable_identity_does_not_prove_ownership() -> None:
    payload = _payload()
    existing = [
        {
            "room_id": "107",
            "title": "Schedule Assistant IU Auto: Algorithms (lec)",
            "start": "2026-06-08T14:20:00+03:00",
            "end": "2026-06-08T15:50:00+03:00",
            "categories": ["Auto", "core", "BS_Y1", "Algorithms"],
        },
    ]
    matcher = BookingMatcher([], existing)
    coverage = matcher.coverage(payload)
    assert not coverage.complete
    assert matcher.conflicts(payload, coverage)
    assert not matcher.extra_bookings([coverage])


def test_same_categories_do_not_merge_lab_audiences() -> None:
    payload = {**_payload(), "title": "Algorithms (lab, G1)"}
    booking = {**payload, "title": "Auto: Algorithms (lab, G2)"}
    assert not BookingMatcher([booking]).coverage(payload).complete


def test_weekly_payload_matches_single_calendar_instance() -> None:
    payload = {
        "room_id": "107",
        "title": "Algorithms (lec)",
        "start": "2026-06-08T14:20:00+03:00",
        "end": "2026-06-08T15:50:00+03:00",
        "categories": ["core", "BS_Y1", "Algorithms"],
        "recurrence": {
            "kind": "weekly_until",
            "weekday": "monday",
            "start_date": "2026-06-01",
            "until_date": "2026-08-02",
        },
    }
    booking = {
        "room_id": "107",
        "title": "Schedule Assistant IU Auto: Algorithms (lec)",
        "start": "2026-06-15T14:20:00+03:00",
        "end": "2026-06-15T15:50:00+03:00",
        "categories": ["Auto", "core", "BS_Y1", "Algorithms"],
    }
    coverage = BookingMatcher([booking]).coverage(payload)
    assert {start.day for start, _ in coverage.covered} == {15}
    assert not coverage.complete


def test_cyrillic_course_category_removed_by_exchange_still_matches() -> None:
    payload = {
        "room_id": "318",
        "title": "Прикладная статистика в анализе данных (lec)",
        "start": "2026-08-24T14:20:00+03:00",
        "end": "2026-08-24T15:50:00+03:00",
        "categories": ["core", "B24-MFAI-01", "Прикладная статистика в анализе данных"],
        "recurrence": {
            "kind": "weekly_until",
            "weekday": "monday",
            "start_date": "2026-08-24",
            "until_date": "2026-12-21",
        },
    }
    booking = {
        "room_id": "318",
        "title": "Auto: Прикладная статистика в анализе данных (lec)",
        "start": "2026-08-24T14:20:00+03:00",
        "end": "2026-08-24T15:50:00+03:00",
        "categories": ["Auto", "core", "B24-MFAI-01"],
        "recurrence": (
            "<t:WeeklyRecurrence><t:DaysOfWeek>Monday</t:DaysOfWeek></t:WeeklyRecurrence>"
            "<t:StartDate>2026-08-24</t:StartDate><t:EndDate>2026-12-21</t:EndDate>"
        ),
        "outlook_booking_id": "booking-1",
        "recurrence_complete": True,
    }

    matcher = BookingMatcher([booking])
    coverage = matcher.coverage(payload)
    assert coverage.complete
    assert not matcher.extra_bookings([coverage])


def test_sanitized_categories_require_exact_title() -> None:
    payload = {
        "room_id": "318",
        "title": "Прикладная статистика в анализе данных (lec)",
        "start": "2026-08-24T14:20:00+03:00",
        "end": "2026-08-24T15:50:00+03:00",
        "categories": ["core", "B24-MFAI-01", "Прикладная статистика в анализе данных"],
        "recurrence": {
            "kind": "weekly_until",
            "weekday": "monday",
            "start_date": "2026-08-24",
            "until_date": "2026-12-21",
        },
    }
    booking = {
        "room_id": "318",
        "title": "Auto: Другой предмет (lec)",
        "start": "2026-08-24T14:20:00+03:00",
        "end": "2026-08-24T15:50:00+03:00",
        "categories": ["Auto", "core", "B24-MFAI-01"],
        "recurrence": (
            "<t:WeeklyRecurrence><t:DaysOfWeek>Monday</t:DaysOfWeek></t:WeeklyRecurrence>"
            "<t:StartDate>2026-08-24</t:StartDate><t:EndDate>2026-12-21</t:EndDate>"
        ),
        "outlook_booking_id": "booking-1",
        "recurrence_complete": True,
    }

    matcher = BookingMatcher([booking])
    coverage = matcher.coverage(payload)
    assert not coverage.complete
    assert matcher.extra_bookings([coverage]) == [("id:booking-1", booking, False)]
