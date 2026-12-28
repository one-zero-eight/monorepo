import datetime as dtm
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass

from src.schedule_assistant.modules.schedule.schemas import ComponentPlacement, PlacementProgress, PlacementStatus
from src.schedule_assistant.modules.schedule_config.schemas import (
    ComponentSessionSeries,
    CourseConfig,
    CoursesConfig,
    SectionsConfig,
    TermConfig,
)
from src.schedule_assistant.modules.schedule_config.semester_windows import (
    resolve_audience_days,
    resolve_session_window,
)
from src.schedule_assistant.modules.schedule_config.validation import build_selector_map, expand_group_tokens
from src.schedule_assistant.modules.schedule_config.weekly_dates import active_weekly_dates, expand_weekly_slot
from src.schedule_assistant.weekday import week_start_for_date


@dataclass
class AudiencePlacement:
    groups: tuple[str, ...]
    weekly_counts: set[int]
    occurrences: int
    has_empty_series: bool

    def progress(self, component: CourseConfig.Component) -> PlacementProgress:
        required = component.per_week or component.per_semester
        placed = min(self.weekly_counts) if component.per_week else self.occurrences
        if not placed and not (component.per_week and max(self.weekly_counts)):
            status = PlacementStatus.EMPTY
        elif self.has_empty_series or (required and placed < required):
            status = PlacementStatus.PARTIAL
        else:
            status = PlacementStatus.COVERED
        return PlacementProgress(status=status, placed=placed, required=required)


def _count_placements(
    component: CourseConfig.Component,
    sessions: list[ComponentSessionSeries],
    groups: tuple[str, ...],
    sections: SectionsConfig,
    term: TermConfig | None,
    selected: TermConfig.DateRange | None,
) -> AudiencePlacement:
    has_empty_series = any(not s.weekly_pattern and not s.dates_pattern for s in sessions)
    if term is None:
        weekly = sum(len(s.weekly_pattern or []) for s in sessions)
        return AudiencePlacement(
            groups, {weekly}, weekly + sum(len(s.dates_pattern or []) for s in sessions), has_empty_series
        )

    counts: Counter[dtm.date] = Counter()
    complete_weeks: set[dtm.date] = set()
    occurrences = 0
    for session in sessions:
        tokens = session.audience or component.audience
        window = resolve_session_window(term, tokens, session.active, sections=sections)
        if window is None:
            continue
        # Semester quotas always count actual meetings across all blocks.
        if selected and not (component.per_semester and not component.per_week):
            start = max(window.start_date, selected.start_date)
            end = min(window.end_date, selected.end_date)
            if start > end:
                continue
            window = TermConfig.DateRange(start_date=start, end_date=end)

        days = resolve_audience_days(term, tokens, sections=sections)
        dates = [o.date for o in session.dates_pattern or [] if window.start_date <= o.date <= window.end_date]
        occurrences += len(dates)
        if component.per_week and session.dates_pattern:
            # Explicit occurrences can leave an entire week empty inside an active series.
            week = week_start_for_date(window.start_date, term.starting_day)
            while week + dtm.timedelta(days=6) <= window.end_date:
                if week >= window.start_date:
                    complete_weeks.add(week)
                week += dtm.timedelta(weeks=1)
        sources = dates
        for slot in session.weekly_pattern or []:
            if slot.weekday not in days:
                continue
            if component.per_week:
                # Alternation and individual edits do not change the weekly template.
                sources.extend(active_weekly_dates(window, slot.weekday, term.starting_day))
            else:
                occurrences += sum(
                    x.occurrence is not None for x in expand_weekly_slot(slot, window, term.starting_day)
                )
        for date in sources:
            week = week_start_for_date(date, term.starting_day)
            counts[week] += 1
            if week >= window.start_date and week + dtm.timedelta(days=6) <= window.end_date:
                complete_weeks.add(week)

    # A partial boundary week cannot prove a shortage. Keep excesses, including
    # those caused by two different blocks sharing the same teaching week.
    weekly_counts = {counts[w] for w in complete_weeks}
    weekly_counts.add(max(counts.values(), default=0))
    return AudiencePlacement(groups, weekly_counts, occurrences, has_empty_series)


def audience_placements(
    component: CourseConfig.Component,
    selector_map: dict[str, set[str]],
    sections: SectionsConfig,
    term: TermConfig | None,
    selected: TermConfig.DateRange | None = None,
) -> Iterator[AudiencePlacement]:
    groups = sorted(expand_group_tokens(component.audience, selector_map))
    sessions = component.sessions or []
    expanded = [(s, expand_group_tokens(s.audience or component.audience, selector_map)) for s in sessions]
    if component.per_group and groups:
        for group in groups:
            relevant = [s for s, audience in expanded if group in audience]
            yield _count_placements(component, relevant, (group,), sections, term, selected)
        return
    relevant = [s for s, audience in expanded if sorted(audience) == groups]
    yield _count_placements(component, relevant, tuple(groups), sections, term, selected)


def placement_status(
    courses: CoursesConfig,
    sections: SectionsConfig,
    term: TermConfig,
    selected: TermConfig.DateRange | None = None,
) -> dict[str, list[ComponentPlacement]]:
    selectors = build_selector_map(sections)
    result: dict[str, list[ComponentPlacement]] = {}
    for course in courses.courses:
        result[course.name] = []
        for component in course.components:
            buckets = list(audience_placements(component, selectors, sections, term, selected))
            by_group = {b.groups[0]: b.progress(component) for b in buckets if component.per_group and b.groups}
            if by_group:
                placed = sum(p.placed for p in by_group.values())
                quota = component.per_week or component.per_semester
                required = quota * len(by_group) if quota else None
                states = {p.status for p in by_group.values()}
                status = states.pop() if len(states) == 1 else PlacementStatus.PARTIAL
                progress = PlacementProgress(status=status, placed=placed, required=required)
            else:
                progress = buckets[0].progress(component)
            result[course.name].append(ComponentPlacement(**progress.model_dump(), by_group=by_group))
    return result
