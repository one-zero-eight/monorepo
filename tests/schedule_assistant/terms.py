import datetime as dtm
from typing import Any

from src.schedule_assistant.modules.schedule_config.schemas import (
    DEFAULT_TEACHING_DAYS,
    DEFAULT_TIME_SLOTS,
    TermConfig,
    TermPeriod,
    TermTimeGrid,
    TermTimeSlot,
)
from src.schedule_assistant.weekday import Weekday

TERM_ID = "fall-2026"
"Term every Schedule Assistant test works in; the repository fixtures create it as published."
TERM = f"/terms/{TERM_ID}"
"Prefix of term-scoped endpoints"


def make_term(
    name: str = "Test term",
    semester: TermConfig.DateRange | None = None,
    *,
    days: list[Weekday] = DEFAULT_TEACHING_DAYS,
    time_slots: list[TermTimeSlot] = DEFAULT_TIME_SLOTS,
    periods: list[TermPeriod] | None = None,
    time_grids: list[TermTimeGrid] | None = None,
    **fields: Any,
) -> TermConfig:
    """Term with a main period `main` over `semester` and a main time grid `main` with `days` and `time_slots`.

    `periods` and `time_grids` are added after the main ones.
    """
    semester = semester or TermConfig.DateRange(start_date=dtm.date(2026, 9, 1), end_date=dtm.date(2026, 12, 27))
    main_period = TermPeriod(id="main", name="Main", start_date=semester.start_date, end_date=semester.end_date)
    main_time_grid = TermTimeGrid(id="main", name="Main", days=days, time_slots=time_slots)
    return TermConfig(
        name=name,
        periods=[main_period, *(periods or [])],
        main_period=main_period.id,
        time_grids=[main_time_grid, *(time_grids or [])],
        main_time_grid=main_time_grid.id,
        **fields,
    )


def term_payload(
    name: str = "Test term",
    semester: dict[str, str] | None = None,
    *,
    days: list[str] | None = None,
    time_slots: list[dict[str, str]] | None = None,
    periods: list[dict[str, Any]] | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """JSON term like `make_term`, for request bodies and YAML/JSON configs."""
    semester = semester or {"start_date": "2026-09-01", "end_date": "2026-12-27"}
    return {
        "name": name,
        "periods": [{"id": "main", "name": "Main", **semester}, *(periods or [])],
        "main_period": "main",
        "time_grids": [
            {
                "id": "main",
                "name": "Main",
                "days": days if days is not None else [day.value for day in DEFAULT_TEACHING_DAYS],
                "time_slots": time_slots
                if time_slots is not None
                else [slot.model_dump(mode="json") for slot in DEFAULT_TIME_SLOTS],
            }
        ],
        "main_time_grid": "main",
        **fields,
    }
