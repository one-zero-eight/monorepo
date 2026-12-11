"""Resolve session active windows (explicit dates or a term period)."""

from src.schedule_assistant.modules.schedule_config.schemas import PeriodRef, SessionActiveWindow, TermConfig


def resolve_active_range(term: TermConfig, active: SessionActiveWindow) -> TermConfig.DateRange:
    if isinstance(active, PeriodRef):
        period = term.period(active.period)
        if period is None:
            raise ValueError(f"Unknown term period {active.period!r}")
        return TermConfig.DateRange(start_date=period.start_date, end_date=period.end_date)
    if active.start_date > active.end_date:
        raise ValueError(
            f"active window start ({active.start_date.isoformat()}) is after end ({active.end_date.isoformat()})"
        )
    return active
