"""Keep several terms: every schedule resource belongs to one term.

The singleton term gets a string id derived from its name (for example, ``fall-2026``), status ``published``
and the revision of ``config_meta``. Rows of groups, courses, instructors, rooms, distribution uploads and
preference invite links move into that term.

Revision ID: w3r4s5t6u7v8
Revises: v2q3r4s5t6u7
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "w3r4s5t6u7v8"
down_revision: str | None = "v2q3r4s5t6u7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEYED_TABLES = {
    "student_groups": "code",
    "courses": "name",
    "instructors": "id",
    "rooms": "id",
}
INDEXED_TABLES = ["distribution_uploads", "preference_invite_links"]


def _term_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    if not slug:
        raise RuntimeError(f"Cannot derive a term id from the term name {name!r}")
    return slug


def _add_term_fk(table: str) -> None:
    op.create_foreign_key(
        f"{table}_term_id_fkey", table, "term", ["term_id"], ["id"], ondelete="CASCADE", onupdate="CASCADE"
    )


def upgrade() -> None:
    bind = op.get_bind()
    terms = bind.execute(sa.text("SELECT id, name FROM term")).all()
    if len(terms) > 1:
        raise RuntimeError(f"Expected at most one singleton term, found {len(terms)}")
    term_id = _term_id(terms[0].name) if terms else None
    if term_id is None:
        for table in [*KEYED_TABLES, *INDEXED_TABLES]:
            if bind.scalar(sa.text(f'SELECT count(*) FROM "{table}"')):  # noqa: S608
                raise RuntimeError(f"Table {table!r} has rows but there is no term to move them into")

    old_revision = bind.scalar(sa.text("SELECT revision FROM config_meta WHERE id = 1")) or 0
    op.alter_column("term", "id", server_default=None)
    op.alter_column("term", "id", type_=sa.String(), postgresql_using="id::text")
    op.add_column("term", sa.Column("status", sa.String(), nullable=True))
    op.add_column("term", sa.Column("revision", sa.Integer(), nullable=True))
    if term_id is not None:
        bind.execute(
            sa.text("UPDATE term SET id = :term_id, status = 'published', revision = :revision"),
            {"term_id": term_id, "revision": old_revision},
        )
    op.alter_column("term", "status", nullable=False)
    op.alter_column("term", "revision", nullable=False)
    op.execute("DROP SEQUENCE IF EXISTS term_id_seq")
    op.drop_table("config_meta")

    for table, key in KEYED_TABLES.items():
        op.add_column(table, sa.Column("term_id", sa.String(), nullable=True))
        if term_id is not None:
            bind.execute(sa.text(f'UPDATE "{table}" SET term_id = :term_id'), {"term_id": term_id})  # noqa: S608
        op.alter_column(table, "term_id", nullable=False)
        op.drop_constraint(f"{table}_pkey", table, type_="primary")
        op.create_primary_key(f"{table}_pkey", table, ["term_id", key])
        _add_term_fk(table)

    for table in INDEXED_TABLES:
        op.add_column(table, sa.Column("term_id", sa.String(), nullable=True))
        if term_id is not None:
            bind.execute(sa.text(f'UPDATE "{table}" SET term_id = :term_id'), {"term_id": term_id})  # noqa: S608
        op.alter_column(table, "term_id", nullable=False)
        op.create_index(f"ix_{table}_term_id", table, ["term_id"])
        _add_term_fk(table)


def downgrade() -> None:
    raise NotImplementedError(
        "Cannot fold several terms back into the singleton term without losing data. "
        "Recover from a verified backup taken before this migration."
    )
