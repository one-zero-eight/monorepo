"""Keep public notes only on courses: drop per-occurrence and per-edit notes.

Revision ID: u1p2q3r4s5t6
Revises: t0n1o2p3q4r5
"""

from collections.abc import Sequence
from copy import deepcopy
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "u1p2q3r4s5t6"
down_revision: str | None = "t0n1o2p3q4r5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_EDIT_OVERRIDES = ("date", "start_time", "end_time", "room", "instructor")


def migrate_edits(edits: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    migrated = []
    for edit in edits:
        stripped = {key: value for key, value in edit.items() if key != "notes"}
        if not stripped.get("cancel") and all(stripped.get(key) is None for key in _EDIT_OVERRIDES):
            continue
        migrated.append(stripped)
    return migrated or None


def migrate_components(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    migrated = deepcopy(components)
    for component in migrated:
        for session in component.get("sessions") or []:
            for slot in session.get("weekly_pattern") or []:
                if isinstance(slot.get("edits"), list):
                    slot["edits"] = migrate_edits(slot["edits"])
            for occurrence in session.get("dates_pattern") or []:
                occurrence.pop("notes", None)
    return migrated


def upgrade() -> None:
    connection = op.get_bind()
    courses = sa.table(
        "courses",
        sa.column("name", sa.String),
        sa.column("components", sa.JSON),
    )
    meta = sa.table("config_meta", sa.column("id", sa.Integer), sa.column("revision", sa.Integer))
    changed = False
    for course in connection.execute(sa.select(courses)).mappings().all():
        migrated_components = migrate_components(course["components"] or [])
        if migrated_components != (course["components"] or []):
            connection.execute(
                courses.update().where(courses.c.name == course["name"]).values(components=migrated_components)
            )
            changed = True
    if changed:
        connection.execute(meta.update().values(revision=meta.c.revision + 1))


def downgrade() -> None:
    raise NotImplementedError("Dropped per-occurrence notes cannot be restored.")
