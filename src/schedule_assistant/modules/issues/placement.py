import datetime as dtm
from collections import defaultdict
from collections.abc import Iterator, Sequence

from src.schedule_assistant.modules.issues.schemas import OccurrencePlacement, ScheduledMeeting, WeeklyPatternPlacement
from src.schedule_assistant.modules.schedule_config.schemas import TermConfig, WeeklyPatternSlot
from src.schedule_assistant.modules.schedule_config.weekly_dates import expand_weekly_slot
from src.schedule_assistant.weekday import Weekday, week_start_for_date


def _concrete_meetings(
    meeting: ScheduledMeeting,
    start_date: dtm.date,
    end_date: dtm.date,
    starting_day: Weekday,
) -> Iterator[ScheduledMeeting]:
    placement = meeting.placement
    if isinstance(placement, OccurrencePlacement):
        if start_date <= placement.date <= end_date:
            yield meeting
        return

    # A destination query must still see moves originating outside that query.
    selected_weeks = [week_start_for_date(edit.select_week, starting_day) for edit in placement.edits]
    source_start = placement.start_date or min([start_date, *selected_weeks])
    source_end = placement.end_date or max([end_date, *(week + dtm.timedelta(days=6) for week in selected_weeks)])
    slot = WeeklyPatternSlot(
        weekday=placement.weekday,
        alternation=placement.alternation,
        edits=placement.edits,
        start_time=meeting.start_time,
        end_time=meeting.end_time,
        room=meeting.room,
        instructor=meeting.instructor,
    )
    window = TermConfig.DateRange(start_date=source_start, end_date=source_end)
    for resolved in expand_weekly_slot(slot, window, starting_day):
        occurrence = resolved.occurrence
        if occurrence is None or not start_date <= occurrence.date <= end_date:
            continue
        yield meeting.model_copy(
            update={
                "placement": OccurrencePlacement(date=occurrence.date),
                "start_time": occurrence.start_time,
                "end_time": occurrence.end_time,
                "room": occurrence.room,
                "instructor": occurrence.instructor,
            }
        )


def iter_concrete_dates(
    meeting: ScheduledMeeting,
    *,
    start_date: dtm.date,
    end_date: dtm.date,
    starting_day: Weekday | None = None,
) -> Iterator[dtm.date]:
    day = starting_day or (
        meeting.placement.starting_day if isinstance(meeting.placement, WeeklyPatternPlacement) else Weekday.MONDAY
    )
    for concrete in _concrete_meetings(meeting, start_date, end_date, day):
        assert isinstance(concrete.placement, OccurrencePlacement)
        yield concrete.placement.date


def meetings_overlap(
    meeting1: ScheduledMeeting,
    meeting2: ScheduledMeeting,
    *,
    count_touching: bool = False,
    start_date: dtm.date | None = None,
    end_date: dtm.date | None = None,
    starting_day: Weekday | None = None,
) -> bool:
    placement1 = meeting1.placement
    placement2 = meeting2.placement
    if isinstance(placement1, OccurrencePlacement) and isinstance(placement2, OccurrencePlacement):
        if placement1.date != placement2.date:
            return False
        if start_date is not None and placement1.date < start_date:
            return False
        if end_date is not None and placement1.date > end_date:
            return False
        return _times_overlap(meeting1, meeting2, count_touching=count_touching)

    # Without an explicit query, include both semester windows and moved dates.
    # Unbounded patterns repeat within 14 days; sample a cycle beyond all edits.
    bounds: list[dtm.date] = []
    unbounded = False
    for meeting in (meeting1, meeting2):
        placement = meeting.placement
        if isinstance(placement, OccurrencePlacement):
            bounds.append(placement.date)
            continue
        bounds.extend(date for date in (placement.start_date, placement.end_date) if date is not None)
        for edit in placement.edits:
            bounds.append(edit.select_week)
            if edit.date is not None:
                bounds.append(edit.date)
        unbounded |= placement.start_date is None or placement.end_date is None
    if not bounds:
        bounds = [dtm.date(2000, 1, 3)]
    query_start = start_date or min(bounds)
    query_end = end_date or (max(bounds) + dtm.timedelta(days=21) if unbounded else max(bounds))
    concrete: list[list[ScheduledMeeting]] = []
    for meeting in (meeting1, meeting2):
        day = starting_day or (
            meeting.placement.starting_day if isinstance(meeting.placement, WeeklyPatternPlacement) else Weekday.MONDAY
        )
        concrete.append(list(_concrete_meetings(meeting, query_start, query_end, day)))
    return any(
        first.placement == second.placement and _times_overlap(first, second, count_touching=count_touching)
        for first in concrete[0]
        for second in concrete[1]
    )


def _clock_time(value: dtm.time) -> dtm.time:
    """Compare schedule times by clock fields only (ignore tzinfo)."""
    if value.tzinfo is None:
        return value
    return value.replace(tzinfo=None)


def _times_overlap(
    meeting1: ScheduledMeeting,
    meeting2: ScheduledMeeting,
    *,
    count_touching: bool = False,
) -> bool:
    start_a, end_a = _clock_time(meeting1.start_time), _clock_time(meeting1.end_time)
    start_b, end_b = _clock_time(meeting2.start_time), _clock_time(meeting2.end_time)
    if count_touching:
        return start_a <= end_b and start_b <= end_a
    return start_a < end_b and start_b < end_a


def overlapping_index_pairs(
    indexed_meetings: Sequence[tuple[int, ScheduledMeeting]],
    *,
    count_touching: bool = False,
) -> Iterator[tuple[int, int]]:
    """Yield index pairs that overlap.

    Occurrence meetings are partitioned by date (O(sum_d n_d^2) instead of O(n^2)
    across the whole semester). Weekly patterns fall back to full expansion.
    """
    by_date: dict[dtm.date, list[tuple[int, ScheduledMeeting]]] = defaultdict(list)
    patterns: list[tuple[int, ScheduledMeeting]] = []
    for index, meeting in indexed_meetings:
        placement = meeting.placement
        if isinstance(placement, OccurrencePlacement):
            by_date[placement.date].append((index, meeting))
        else:
            patterns.append((index, meeting))

    for day_meetings in by_date.values():
        for i, (ind1, meeting1) in enumerate(day_meetings):
            for ind2, meeting2 in day_meetings[i + 1 :]:
                if _times_overlap(meeting1, meeting2, count_touching=count_touching):
                    yield ind1, ind2

    if not patterns:
        return

    for i, (ind1, meeting1) in enumerate(patterns):
        for ind2, meeting2 in patterns[i + 1 :]:
            if meetings_overlap(meeting1, meeting2, count_touching=count_touching):
                yield ind1, ind2

    occurrences = [item for day_meetings in by_date.values() for item in day_meetings]
    for ind1, meeting1 in patterns:
        for ind2, meeting2 in occurrences:
            if meetings_overlap(meeting1, meeting2, count_touching=count_touching):
                yield ind1, ind2


def meeting_sort_key(meeting: ScheduledMeeting) -> tuple[str | None, dtm.time]:
    placement = meeting.placement
    start = _clock_time(meeting.start_time)
    if isinstance(placement, OccurrencePlacement):
        return (placement.date.isoformat(), start)
    return (placement.weekday.value, start)
