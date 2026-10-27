"""Move public notes from session series onto courses.

Revision ID: r8l9m0n1o2p3
Revises: q7k8l9m0n1o2
"""

from collections.abc import Sequence
from copy import deepcopy
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "r8l9m0n1o2p3"
down_revision: str | None = "q7k8l9m0n1o2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def collect_course_notes(components: list[dict[str, Any]]) -> str:
    """Lift distinct non-empty series notes onto the course, preserving order."""
    seen: set[str] = set()
    parts: list[str] = []
    for component in components:
        for session in component.get("sessions") or []:
            note = session.get("notes")
            if not isinstance(note, str):
                continue
            text = note.strip()
            if not text or text in seen:
                continue
            seen.add(text)
            parts.append(text)
    return "\n\n".join(parts)


def strip_session_notes(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    migrated = deepcopy(components)
    for component in migrated:
        for session in component.get("sessions") or []:
            session.pop("notes", None)
    return migrated


def migrate_course(course: dict[str, Any]) -> dict[str, Any]:
    migrated = deepcopy(course)
    components = migrated.get("components") or []
    if not migrated.get("notes"):
        migrated["notes"] = collect_course_notes(components)
    else:
        migrated["notes"] = str(migrated["notes"])
    migrated["components"] = strip_session_notes(components)
    return migrated


def migrate_config(payload: dict[str, Any]) -> dict[str, Any]:
    migrated = deepcopy(payload)
    migrated["courses"] = [migrate_course(course) for course in migrated.get("courses") or []]
    return migrated


def upgrade() -> None:
    op.add_column("courses", sa.Column("notes", sa.String(), nullable=False, server_default=""))
    connection = op.get_bind()
    courses = sa.table(
        "courses",
        sa.column("name", sa.String),
        sa.column("components", sa.JSON),
        sa.column("notes", sa.String),
    )
    meta = sa.table("config_meta", sa.column("id", sa.Integer), sa.column("revision", sa.Integer))
    changed = False
    for course in connection.execute(sa.select(courses)).mappings().all():
        migrated = migrate_course(
            {"name": course["name"], "components": course["components"], "notes": course["notes"]}
        )
        if migrated["notes"] != course["notes"] or migrated["components"] != course["components"]:
            connection.execute(
                courses.update()
                .where(courses.c.name == course["name"])
                .values(notes=migrated["notes"], components=migrated["components"])
            )
            changed = True
    if changed:
        connection.execute(meta.update().values(revision=meta.c.revision + 1))
    op.alter_column("courses", "notes", server_default=None)


def downgrade() -> None:
    raise NotImplementedError("Course-level notes cannot be losslessly restored onto series.")
