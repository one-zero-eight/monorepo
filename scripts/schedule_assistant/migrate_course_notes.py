"""Migrate a YAML schedule export: lift series notes onto courses; dry-run by default.

Use --write to update the input file after reviewing the printed report. Database
rows are migrated separately by `uv run -m src.migrations schedule_assistant`.
"""

import argparse
import importlib
import json
from pathlib import Path

import yaml

migration = importlib.import_module("src.schedule_assistant.alembic.versions._2026_10_26_21_00_course_notes")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--write", action="store_true", help="Update the YAML file in place")
    args = parser.parse_args()
    original = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    migrated = migration.migrate_config(original)
    report = []
    for before, after in zip(original.get("courses") or [], migrated.get("courses") or [], strict=True):
        report.append(
            {
                "course": after["name"],
                "notes_before": before.get("notes") or "",
                "notes_after": after.get("notes") or "",
                "changed": before != after,
            }
        )
    print(
        json.dumps(
            {"dry_run": not args.write, "changed": original != migrated, "courses": report},
            ensure_ascii=False,
            indent=2,
        )
    )
    if not args.write or original == migrated:
        return
    from src.schedule_assistant.modules.schedule_config.schemas import ScheduleConfig

    ScheduleConfig.model_validate(migrated)
    args.config.write_text(
        yaml.safe_dump(migrated, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
