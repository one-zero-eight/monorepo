"""Migrate a YAML schedule export to block-bound series; dry-run by default.

Use --write to update the input file after reviewing the printed report. Database
rows are migrated separately by `uv run -m src.migrations schedule_assistant`.
"""

import argparse
import importlib
import json
from collections import Counter
from pathlib import Path

import yaml

migration = importlib.import_module("src.schedule_assistant.alembic.versions._2026_10_26_20_00_bind_session_blocks")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--write", action="store_true", help="Update the YAML file in place")
    args = parser.parse_args()
    original = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    migrated, report = migration.migrate_config(original)
    changes = [
        item
        for item in report
        if item["components_before"] != item["components_after"] or item["bound_series"] or item["warnings"]
    ]
    print(
        json.dumps(
            {"dry_run": not args.write, "changed": original != migrated, "courses": changes},
            ensure_ascii=False,
            indent=2,
        )
    )
    if not args.write or original == migrated:
        return
    # Validate the complete target contract before replacing the source file.
    from src.schedule_assistant.modules.schedule.domain import meetings_from_schedule_config
    from src.schedule_assistant.modules.schedule_config.schemas import (
        CoursesConfig,
        InstructorConfig,
        RoomConfig,
        ScheduleConfig,
        SectionsConfig,
    )
    from src.schedule_assistant.modules.schedule_config.validation import (
        ValidationContext,
        validate_courses,
        validate_term,
    )

    config = ScheduleConfig.model_validate(migrated)
    context = ValidationContext(
        term=config.term,
        sections=SectionsConfig(sections=config.term.sections, students_groups=config.students_groups),
        rooms=RoomConfig(rooms=config.rooms),
        instructors=InstructorConfig(instructors=config.instructors),
        courses=CoursesConfig(courses=config.courses),
    )
    errors = validate_term(config.term) + validate_courses(context.courses, context)
    if errors:
        parser.error("Target configuration is invalid:\n" + "\n".join(errors))

    # The old export is parsed with the target schema after removing only the
    # retired course metadata. Equal multisets prove no meeting was lost,
    # duplicated, moved, or otherwise changed by this data transformation.
    baseline = {
        **original,
        "courses": [
            {key: value for key, value in course.items() if key != "blocks"} for course in original.get("courses", [])
        ],
    }
    before = ScheduleConfig.model_validate(baseline)

    def meeting_counts(value: ScheduleConfig) -> Counter[str]:
        sections = SectionsConfig(sections=value.term.sections, students_groups=value.students_groups)
        return Counter(
            meeting.model_dump_json()
            for meeting in meetings_from_schedule_config(CoursesConfig(courses=value.courses), sections, value.term)
        )

    if meeting_counts(before) != meeting_counts(config):
        parser.error("Migration changes concrete meetings; the source file was not modified")
    print("Verified: concrete meetings are unchanged.")
    args.config.write_text(yaml.safe_dump(migrated, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")


if __name__ == "__main__":
    main()
