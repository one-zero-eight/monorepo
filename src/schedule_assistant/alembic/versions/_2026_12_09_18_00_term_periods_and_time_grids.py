"""Describe term dates as named periods and term days and slots as named time grids.

For every term:
- the term dates become the main period ``main``; teaching blocks become periods with the same ids, and session
  series that referenced a block as ``{block: <id>}`` reference the period as ``{period: <id>}``;
- every distinct program ``semester`` becomes a period named after its dates, and the program references it; a
  program whose dates equal the term dates simply uses the main period;
- the term days and slots become the main time grid ``main``; every distinct program ``time_slots`` list becomes a
  numbered time grid with the term days, and the program references it.

Rename the generated periods and time grids in the editor.

Revision ID: x4s5t6u7v8w9
Revises: w3r4s5t6u7v8
"""

import datetime as dtm
import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "x4s5t6u7v8w9"
down_revision: str | None = "w3r4s5t6u7v8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAIN_ID = "main"


def _date_label(value: str) -> str:
    return dtm.date.fromisoformat(value).strftime("%d.%m.%Y")


def _convert_term(row: Any) -> dict[str, Any]:
    main_dates = (row.semester_start.isoformat(), row.semester_end.isoformat())
    periods: list[dict[str, Any]] = [
        {"id": MAIN_ID, "name": "Main", "name_ru": "Основной", "start_date": main_dates[0], "end_date": main_dates[1]}
    ]
    for block in row.blocks or []:
        if block["id"] == MAIN_ID:
            raise RuntimeError(f"Term {row.id!r}: block id {MAIN_ID!r} clashes with the main period")
        periods.append(
            {
                "id": block["id"],
                "name": block["name"],
                "name_ru": block.get("name_ru"),
                "start_date": block["start_date"],
                "end_date": block["end_date"],
            }
        )
    time_grids: list[dict[str, Any]] = [
        {"id": MAIN_ID, "name": "Main", "name_ru": "Основная", "days": row.days, "time_slots": row.time_slots}
    ]
    period_ids: dict[tuple[str, str], str] = {}
    time_grid_ids: dict[str, str] = {}
    taken_ids = {period["id"] for period in periods}
    sections = row.sections or []
    for section in sections:
        for program in section.get("programs") or []:
            semester = program.pop("semester", None)
            if semester and (semester["start_date"], semester["end_date"]) != main_dates:
                key = (semester["start_date"], semester["end_date"])
                if key not in period_ids:
                    period_id = f"period_{len(period_ids) + 1}"
                    if period_id in taken_ids:
                        raise RuntimeError(f"Term {row.id!r}: period id {period_id!r} clashes with a block")
                    period_ids[key] = period_id
                    label = f"{_date_label(key[0])} – {_date_label(key[1])}"
                    periods.append(
                        {"id": period_id, "name": label, "name_ru": label, "start_date": key[0], "end_date": key[1]}
                    )
                program["period"] = period_ids[key]
            time_slots = program.pop("time_slots", None)
            if time_slots:
                key = json.dumps(time_slots, sort_keys=True)
                if key not in time_grid_ids:
                    number = len(time_grid_ids) + 1
                    time_grid_ids[key] = f"time_grid_{number}"
                    time_grids.append(
                        {
                            "id": time_grid_ids[key],
                            "name": f"Time grid {number}",
                            "name_ru": f"Сетка пар {number}",
                            "days": row.days,
                            "time_slots": time_slots,
                        }
                    )
                program["time_grid"] = time_grid_ids[key]
    return {
        "periods": periods,
        "main_period": MAIN_ID,
        "time_grids": time_grids,
        "main_time_grid": MAIN_ID,
        "sections": sections,
    }


def _convert_components(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for component in components:
        for session in component.get("sessions") or []:
            active = session.get("active")
            if isinstance(active, dict) and "block" in active:
                session["active"] = {"period": active["block"]}
    return components


def upgrade() -> None:
    op.add_column("term", sa.Column("periods", sa.JSON(), nullable=True))
    op.add_column("term", sa.Column("main_period", sa.String(), nullable=True))
    op.add_column("term", sa.Column("time_grids", sa.JSON(), nullable=True))
    op.add_column("term", sa.Column("main_time_grid", sa.String(), nullable=True))
    bind = op.get_bind()
    term_table = sa.table(
        "term",
        sa.column("id", sa.String()),
        sa.column("semester_start", sa.Date()),
        sa.column("semester_end", sa.Date()),
        sa.column("days", sa.JSON()),
        sa.column("time_slots", sa.JSON()),
        sa.column("blocks", sa.JSON()),
        sa.column("sections", sa.JSON()),
        sa.column("periods", sa.JSON()),
        sa.column("main_period", sa.String()),
        sa.column("time_grids", sa.JSON()),
        sa.column("main_time_grid", sa.String()),
    )
    for row in bind.execute(sa.select(term_table)).all():
        bind.execute(term_table.update().where(term_table.c.id == row.id).values(**_convert_term(row)))

    courses_table = sa.table(
        "courses",
        sa.column("term_id", sa.String()),
        sa.column("name", sa.String()),
        sa.column("components", sa.JSON()),
    )
    for row in bind.execute(sa.select(courses_table)).all():
        bind.execute(
            courses_table.update()
            .where(courses_table.c.term_id == row.term_id, courses_table.c.name == row.name)
            .values(components=_convert_components(row.components))
        )

    for column in ("periods", "main_period", "time_grids", "main_time_grid"):
        op.alter_column("term", column, nullable=False)
    for column in ("semester_start", "semester_end", "days", "time_slots", "blocks"):
        op.drop_column("term", column)


def downgrade() -> None:
    raise NotImplementedError(
        "Cannot fold periods and time grids back into one term window, blocks and program overrides: "
        "time grids may have different days. Recover from a verified backup taken before this migration."
    )
