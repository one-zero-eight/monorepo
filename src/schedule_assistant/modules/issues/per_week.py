from src.schedule_assistant.modules.issues.issue_text import attach_issue_text
from src.schedule_assistant.modules.issues.schemas import IssueTypeEnum, PerWeekIssue
from src.schedule_assistant.modules.schedule.placement import audience_placements
from src.schedule_assistant.modules.schedule_config.schemas import CoursesConfig, SectionsConfig, TermConfig
from src.schedule_assistant.modules.schedule_config.validation import build_selector_map


def per_week_issues_from_schedule_config(
    courses: CoursesConfig,
    sections: SectionsConfig,
    term: TermConfig | None = None,
) -> list[PerWeekIssue]:
    selector_map = build_selector_map(sections)
    issues: list[PerWeekIssue] = []
    for course in courses.courses:
        for component in course.components:
            if component.per_week is None:
                continue
            for bucket in audience_placements(component, selector_map, sections, term):
                if not bucket.groups:
                    continue
                for actual in sorted(bucket.weekly_counts):
                    if actual == component.per_week:
                        continue
                    issue = PerWeekIssue(
                        issue_type=IssueTypeEnum.PER_WEEK,
                        course_name=course.name,
                        component_tag=component.tag,
                        student_groups=bucket.groups,
                        expected_per_week=component.per_week,
                        actual_per_week=actual,
                    )
                    attach_issue_text(issue)
                    issues.append(issue)
    return issues
