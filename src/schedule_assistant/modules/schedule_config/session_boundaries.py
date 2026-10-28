"""Resolve session active windows (explicit dates or a term block)."""

from src.schedule_assistant.modules.schedule_config.schemas import BlockRef, SessionActiveWindow, TermConfig


def resolve_active_range(term: TermConfig, active: SessionActiveWindow) -> TermConfig.DateRange:
    if isinstance(active, BlockRef):
        block = next((item for item in term.blocks if item.id == active.block), None)
        if block is None:
            raise ValueError(f"Unknown term block {active.block!r}")
        return TermConfig.DateRange(start_date=block.start_date, end_date=block.end_date)
    if active.start_date > active.end_date:
        raise ValueError(
            f"active window start ({active.start_date.isoformat()}) is after end ({active.end_date.isoformat()})"
        )
    return active
