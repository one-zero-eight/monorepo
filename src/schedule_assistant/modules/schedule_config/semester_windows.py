"""Resolve teaching date windows from the term periods: the main one and those that programs reference."""

import datetime as dtm

from src.schedule_assistant.modules.schedule_config.schemas import (
    SectionConfig,
    SectionsConfig,
    SessionActiveWindow,
    TermConfig,
)
from src.schedule_assistant.modules.schedule_config.session_boundaries import resolve_active_range
from src.schedule_assistant.weekday import Weekday


def _section_list(source: SectionsConfig | TermConfig | list[SectionConfig]) -> list[SectionConfig]:
    if isinstance(source, list):
        return source
    return list(source.sections)


def build_audience_to_program_code(sections: SectionsConfig | TermConfig | list[SectionConfig]) -> dict[str, str]:
    """Map group codes and @selectors to program.code."""
    mapping: dict[str, str] = {}
    for section in _section_list(sections):
        for program in section.programs:
            mapping[f"@{program.code}"] = program.code
            for group in program.groups:
                mapping[group] = program.code
            for track in program.tracks:
                for group in track.groups:
                    mapping[group] = program.code
                mapping[f"@{program.code}/{track.name}"] = program.code
                mapping[f"@{program.code}/{track.code}"] = program.code
    return mapping


def build_program_semester_by_code(
    term: TermConfig,
    sections: SectionsConfig | list[SectionConfig] | None = None,
) -> dict[str, TermConfig.DateRange]:
    """program.code → dates of its own term period (only programs that reference one).

    Unknown period ids are reported by validation; here such programs fall back to the main period.
    """
    periods = {
        period.id: TermConfig.DateRange(start_date=period.start_date, end_date=period.end_date)
        for period in term.periods
    }
    by_code: dict[str, TermConfig.DateRange] = {}
    for section in _section_list(sections if sections is not None else term):
        for program in section.programs:
            if program.period is not None and program.period in periods:
                by_code[program.code] = periods[program.period]
    return by_code


def program_semester_or_term(
    term: TermConfig,
    program_code: str | None,
    *,
    program_semesters: dict[str, TermConfig.DateRange] | None = None,
) -> TermConfig.DateRange:
    overrides = program_semesters if program_semesters is not None else build_program_semester_by_code(term)
    if program_code and program_code in overrides:
        return overrides[program_code]
    return term.semester


def resolve_audience_days(
    term: TermConfig,
    audiences: list[str],
    *,
    sections: SectionsConfig | None = None,
) -> set[Weekday]:
    """Days shared by the audience programs' grids; an unassigned audience uses the main grid."""
    source = sections if sections is not None else term
    mapping = build_audience_to_program_code(source)
    programs = {program.code: program for section in _section_list(source) for program in section.programs}
    days: set[Weekday] | None = None
    for token in audiences:
        program = programs.get(mapping.get(token.strip(), ""))
        grid = (
            term.time_grid(program.time_grid)
            if program is not None and program.time_grid is not None
            else term.main_grid
        )
        if grid is None:
            raise ValueError(f"Unknown time grid for audience {token!r}")
        days = set(grid.days) if days is None else days.intersection(grid.days)
    return days if days is not None else set(term.main_grid.days)


def resolve_audience_semester(
    term: TermConfig,
    audiences: list[str],
    *,
    audience_to_program: dict[str, str] | None = None,
    program_semesters: dict[str, TermConfig.DateRange] | None = None,
    sections: SectionsConfig | None = None,
) -> TermConfig.DateRange | None:
    """Intersection of program windows for session audiences; None if empty."""
    if not audiences:
        return term.semester

    section_source: SectionsConfig | TermConfig = sections if sections is not None else term
    mapping = audience_to_program if audience_to_program is not None else build_audience_to_program_code(section_source)
    overrides = program_semesters if program_semesters is not None else build_program_semester_by_code(term, sections)

    windows: list[TermConfig.DateRange] = []
    for audience in audiences:
        token = audience.strip()
        program_code = mapping.get(token)
        windows.append(program_semester_or_term(term, program_code, program_semesters=overrides))

    start = max(window.start_date for window in windows)
    end = min(window.end_date for window in windows)
    if start > end:
        return None
    return TermConfig.DateRange(start_date=start, end_date=end)


def resolve_session_window(
    term: TermConfig,
    audiences: list[str],
    active: SessionActiveWindow | None,
    *,
    audience_to_program: dict[str, str] | None = None,
    program_semesters: dict[str, TermConfig.DateRange] | None = None,
    sections: SectionsConfig | None = None,
) -> TermConfig.DateRange | None:
    """Intersect resolved active bounds with audience dates.

    Without active, preserve program periods verbatim, including dates outside
    the default term semester. Invalid selectors are never ignored.
    """
    resolved_active = resolve_active_range(term, active) if active is not None else None
    window = resolve_audience_semester(
        term,
        audiences,
        audience_to_program=audience_to_program,
        program_semesters=program_semesters,
        sections=sections,
    )
    if resolved_active is None or window is None:
        return window
    start = max(window.start_date, resolved_active.start_date)
    end = min(window.end_date, resolved_active.end_date)
    if start > end:
        return None
    return TermConfig.DateRange(start_date=start, end_date=end)


def union_semester_window(term: TermConfig) -> TermConfig.DateRange:
    """Bounding box of all term periods."""
    return TermConfig.DateRange(
        start_date=min(period.start_date for period in term.periods),
        end_date=max(period.end_date for period in term.periods),
    )


def meeting_dates_in_window(
    window: TermConfig.DateRange,
    weekday_python: int,
) -> list[dtm.date]:
    dates: list[dtm.date] = []
    current = window.start_date
    while current <= window.end_date:
        if current.weekday() == weekday_python:
            dates.append(current)
        current += dtm.timedelta(days=1)
    return dates
