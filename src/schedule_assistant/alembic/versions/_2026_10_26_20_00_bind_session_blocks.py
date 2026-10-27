"""Bind series to term blocks and merge compatible logical components.

Revision ID: q7k8l9m0n1o2
Revises: p6j7k8l9m0n1

The transformation is frozen here so the offline YAML migration and database
upgrade use the same rules without depending on evolving application schemas.
"""

import logging
from collections import Counter
from collections.abc import Sequence
from copy import deepcopy
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "q7k8l9m0n1o2"
down_revision: str | None = "p6j7k8l9m0n1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")


def migrate_components(
    components: list[dict[str, Any]], blocks: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Preserve all series and incompatible components, remapping dependencies."""
    components = deepcopy(components)
    ranges: dict[tuple[str, str], list[str]] = {}
    for block in blocks:
        key = (str(block["start_date"]), str(block["end_date"]))
        ranges.setdefault(key, []).append(block["id"])
    bound_series = 0
    warnings: list[str] = []
    for component_index, component in enumerate(components):
        for session_index, session in enumerate(component.get("sessions") or []):
            active = session.get("active")
            if session.get("block_id") is not None or active is None:
                continue
            matches = ranges.get((str(active["start_date"]), str(active["end_date"])), [])
            if len(matches) == 1:
                session["block_id"] = matches[0]
                session["active"] = None
                bound_series += 1
            elif len(matches) > 1:
                warnings.append(f"component {component_index}, series {session_index}: ambiguous block range")

    # Compare all teaching requirements, not just the tag. Distinct workloads or
    # enrollment must not silently disappear when components are combined.
    result: list[dict[str, Any]] = []
    old_to_new: dict[int, int] = {}
    source_indices: list[list[int]] = []
    excluded = {"sessions", "instructor_pool", "relates_to"}
    defaults = {"per_week": None, "per_semester": None, "expected_enrollment": None, "per_group": False}

    def signature(component: dict[str, Any]) -> dict[str, Any]:
        fields = defaults | {key: value for key, value in component.items() if key not in excluded}
        audience = fields.get("audience")
        fields["audience"] = sorted(audience if isinstance(audience, list) else [])
        return fields

    # A relationship between two same-tag components cannot become a self-edge.
    related_indices: set[int] = set()
    for index, component in enumerate(components):
        relations = component.get("relates_to")
        for target in relations if isinstance(relations, list) else ([] if relations is None else [relations]):
            if not isinstance(target, int) or not 0 <= target < len(components):
                raise ValueError(f"component {index}: invalid relates_to index {target!r}")
            if components[target].get("tag") == component.get("tag"):
                related_indices.update((index, target))

    for index, component in enumerate(components):
        destination = None
        if component.get("sessions") and index not in related_indices:
            destination = next(
                (
                    target
                    for target, candidate in enumerate(result)
                    if candidate.get("sessions")
                    and not any(source in related_indices for source in source_indices[target])
                    and signature(candidate) == signature(component)
                ),
                None,
            )
        if destination is None:
            old_to_new[index] = len(result)
            result.append(deepcopy(component))
            source_indices.append([index])
            continue
        old_to_new[index] = destination
        source_indices[destination].append(index)
        result[destination]["sessions"].extend(component["sessions"])
        pool = result[destination].setdefault("instructor_pool", [])
        for instructor in component.get("instructor_pool") or []:
            if instructor not in pool:
                pool.append(deepcopy(instructor))

    for target, component in enumerate(result):
        relations: list[int] = []
        had_relations = False
        for source in source_indices[target]:
            value = components[source].get("relates_to")
            if value is None:
                continue
            had_relations = True
            for old_index in value if isinstance(value, list) else [value]:
                new_index = old_to_new[old_index]
                if new_index not in relations:
                    relations.append(new_index)
        if had_relations:
            component["relates_to"] = relations[0] if len(relations) == 1 else relations

    repeated_tags = sorted(tag for tag, count in Counter(component["tag"] for component in result).items() if count > 1)
    if repeated_tags:
        warnings.append(
            "Retained separate components with incompatible audience, workload, dependencies, or no series: "
            + ", ".join(repeated_tags)
        )
    return result, {
        "components_before": len(components),
        "components_after": len(result),
        "bound_series": bound_series,
        "warnings": warnings,
    }


def migrate_config(payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Transform an exported config without rewriting unrelated configuration."""
    migrated = deepcopy(payload)
    blocks = migrated["term"].get("blocks") or []
    report = []
    for course in migrated.get("courses") or []:
        course["components"], changes = migrate_components(course["components"], blocks)
        course.pop("blocks", None)
        report.append({"course": course["name"], **changes})
    return migrated, report


def upgrade() -> None:
    connection = op.get_bind()
    term = sa.table("term", sa.column("blocks", sa.JSON))
    courses = sa.table("courses", sa.column("name", sa.String), sa.column("components", sa.JSON))
    meta = sa.table("config_meta", sa.column("id", sa.Integer), sa.column("revision", sa.Integer))
    blocks = connection.execute(sa.select(term.c.blocks)).scalar_one_or_none() or []
    changed = False
    for course in connection.execute(sa.select(courses)).mappings().all():
        components, report = migrate_components(course["components"], blocks)
        for warning in report["warnings"]:
            logger.warning("%s: %s", course["name"], warning)
        if components != course["components"]:
            connection.execute(courses.update().where(courses.c.name == course["name"]).values(components=components))
            changed = True
        logger.info("%s: %s", course["name"], report)
    op.drop_column("courses", "blocks")
    if changed:
        connection.execute(meta.update().values(revision=meta.c.revision + 1))


def downgrade() -> None:
    raise NotImplementedError(
        "Merged components cannot be losslessly split into their original identities. "
        "Restore a verified backup or implement a reviewed forward migration."
    )
