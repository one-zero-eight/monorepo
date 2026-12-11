from dataclasses import dataclass

from fastapi import HTTPException, status

from src.schedule_assistant.modules.distributions.mapping import section_target_groups
from src.schedule_assistant.modules.issues.schemas import (
    OccurrencePlacement,
    ScheduledMeeting,
    WeeklyPatternPlacement,
)
from src.schedule_assistant.modules.schedule.domain import meetings_from_schedule_config
from src.schedule_assistant.modules.schedule.export_xlsx import export_schedule_xlsx as build_schedule_xlsx
from src.schedule_assistant.modules.schedule.ics import english_group_alias, render_calendar, teacher_alias
from src.schedule_assistant.modules.schedule.schemas import VirtualEventGroup
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from src.schedule_assistant.modules.schedule_config.schemas import (
    CourseConfig,
    CoursesConfig,
    InstructorConfig,
    SectionsConfig,
    StudentsGroups,
    TermConfig,
    WeeklyPatternSlot,
)
from src.schedule_assistant.modules.schedule_config.visibility import (
    filter_courses_for_instructor,
    filter_scheduled_instructors,
    find_instructor_by_email,
    find_instructor_by_id,
    instructor_identity_values,
    meeting_instructor_matches,
)
from src.schedule_assistant.modules.schedule_config.weekly_dates import expand_weekly_slot, normalize_alternation


def _normalize_email(email: str) -> str:
    return email.strip().casefold()


def _instructor_name(instructor: InstructorConfig.Instructor) -> str:
    return (
        (instructor.name_en or "").strip()
        or (instructor.name_ru or "").strip()
        or (instructor.email or "").strip()
        or instructor.id
    )


def _published_student_groups(config_repo: ScheduleConfigRepository) -> list[StudentsGroups]:
    sections = config_repo.get_sections()
    english_section = next((section for section in sections.sections if section.code == "english"), None)
    if english_section is None:
        return []
    return section_target_groups(english_section, sections.students_groups)


def _term_event_groups(config: ScheduleConfigRepository) -> list[VirtualEventGroup]:
    student_groups = [
        VirtualEventGroup(
            alias=english_group_alias(group.code),
            name=group.name or group.code,
            description=f"Schedule for {group.name or group.code}",
            group_code=group.code,
        )
        for group in _published_student_groups(config)
    ]
    instructors = filter_scheduled_instructors(
        config.get_instructors(),
        config.get_courses().courses,
    ).instructors
    instructor_groups = [
        VirtualEventGroup(
            alias=teacher_alias(instructor.email),
            name=_instructor_name(instructor),
            description=f"Schedule for {_instructor_name(instructor)}",
            instructor_id=instructor.id,
        )
        for instructor in instructors
        if instructor.email and instructor.email.strip()
    ]
    groups = student_groups + instructor_groups
    aliases = [group.alias for group in groups]
    if len(aliases) != len(set(aliases)):
        raise RuntimeError("Virtual event group aliases must be unique")
    return groups


def list_virtual_event_groups(configs: list[ScheduleConfigRepository]) -> list[VirtualEventGroup]:
    """Event groups of every given term, one per alias; the latest term (by start date) describes the group."""
    by_alias: dict[str, VirtualEventGroup] = {}
    for config in configs:
        for group in _term_event_groups(config):
            by_alias[group.alias] = group
    return sorted(by_alias.values(), key=lambda group: group.alias)


def _term_predefined_aliases(config: ScheduleConfigRepository, user_email: str) -> set[str]:
    normalized_email = _normalize_email(user_email)
    aliases = {
        english_group_alias(group.code)
        for group in _published_student_groups(config)
        if any(_normalize_email(student) == normalized_email for student in group.students)
    }
    scheduled_instructors = filter_scheduled_instructors(
        config.get_instructors(),
        config.get_courses().courses,
    )
    instructor = find_instructor_by_email(scheduled_instructors, user_email)
    if instructor is not None and instructor.email:
        aliases.add(teacher_alias(instructor.email))
    return aliases


def get_predefined_aliases(configs: list[ScheduleConfigRepository], user_email: str) -> list[str]:
    return sorted({alias for config in configs for alias in _term_predefined_aliases(config, user_email)})


def _concrete_meetings(config: ScheduleConfigRepository) -> list[ScheduledMeeting]:
    term = config.get_term()
    if term is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Schedule term config is required for calendar export",
        )
    return meetings_from_schedule_config(
        config.get_courses(),
        config.get_sections(),
        term=term,
    )


def _calendar_meetings(
    config: ScheduleConfigRepository, courses: list[CourseConfig] | None = None
) -> list[ScheduledMeeting]:
    term = config.get_term()
    if term is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Schedule term config is required for calendar export",
        )
    return meetings_from_schedule_config(
        CoursesConfig(courses=courses) if courses is not None else config.get_courses(),
        config.get_sections(),
        term=term,
        expand_weekly=False,
    )


def _instructor_names(instructors: InstructorConfig) -> dict[str, str]:
    names: dict[str, str] = {}
    for instructor in instructors.instructors:
        label = (instructor.name_en or instructor.name_ru or "").strip()
        if not label:
            continue
        for identifier in (instructor.id, instructor.email, instructor.alias):
            if identifier and identifier.strip():
                names[identifier.strip().casefold()] = label
    return names


def _course_colors(courses: list[CourseConfig]) -> dict[str, str | None]:
    return {course.name: course.color for course in courses}


def _instructor_identities_by_group(
    groups: list[VirtualEventGroup],
    instructors: InstructorConfig,
) -> dict[str, set[str]]:
    identities: dict[str, set[str]] = {}
    for group in groups:
        if group.instructor_id is None:
            continue
        instructor = find_instructor_by_id(instructors, group.instructor_id)
        if instructor is not None:
            identities[group.alias] = instructor_identity_values(instructor)
    return identities


def _teacher_weekly_meetings(meeting: ScheduledMeeting, identity: set[str]) -> list[ScheduledMeeting]:
    placement = meeting.placement
    if not isinstance(placement, WeeklyPatternPlacement):
        return [meeting] if meeting_instructor_matches(meeting.instructor, identity) else []

    if meeting_instructor_matches(meeting.instructor, identity):
        edits = [
            edit.model_copy(update={"cancel": True})
            if edit.instructor is not None and not meeting_instructor_matches(edit.instructor, identity)
            else edit
            for edit in placement.edits
        ]
        return [meeting.model_copy(update={"placement": placement.model_copy(update={"edits": edits})})]

    if placement.start_date is None or placement.end_date is None:
        raise TypeError("Teacher calendar generation requires start and end dates")
    slot = WeeklyPatternSlot(
        weekday=placement.weekday,
        alternation=placement.alternation,
        edits=placement.edits,
        start_time=meeting.start_time,
        end_time=meeting.end_time,
        room=meeting.room,
        instructor=meeting.instructor,
    )
    window = TermConfig.DateRange(start_date=placement.start_date, end_date=placement.end_date)
    occurrences: list[ScheduledMeeting] = []
    for resolved in expand_weekly_slot(slot, window, placement.starting_day):
        occurrence = resolved.occurrence
        if occurrence is None or not meeting_instructor_matches(occurrence.instructor, identity):
            continue
        occurrences.append(
            meeting.model_copy(
                update={
                    "placement": OccurrencePlacement(date=occurrence.date),
                    "start_time": occurrence.start_time,
                    "end_time": occurrence.end_time,
                    "room": occurrence.room,
                    "instructor": occurrence.instructor,
                }
            )
        )
    return occurrences


def _meetings_for_group(
    meetings: list[ScheduledMeeting],
    group: VirtualEventGroup,
    instructor_identities: dict[str, set[str]],
) -> list[ScheduledMeeting]:
    if group.group_code is not None:
        return [meeting for meeting in meetings if group.group_code in meeting.groups]
    identity = instructor_identities.get(group.alias)
    if identity is None:
        return []
    return [teacher_meeting for meeting in meetings for teacher_meeting in _teacher_weekly_meetings(meeting, identity)]


def _meeting_identity(meeting: ScheduledMeeting) -> tuple[object, ...]:
    placement = meeting.placement
    alternation = (
        normalize_alternation(placement.alternation, placement.starting_day)
        if isinstance(placement, WeeklyPatternPlacement)
        else None
    )
    return (
        alternation.anchor_week if alternation else None,
        meeting.course_name,
        meeting.component_tag,
        getattr(placement, "date", None),
        getattr(placement, "weekday", None),
        getattr(placement, "start_date", None),
        getattr(placement, "end_date", None),
        meeting.start_time.replace(tzinfo=None),
        meeting.end_time.replace(tzinfo=None),
        meeting.room,
        tuple(meeting.instructor) if isinstance(meeting.instructor, list) else meeting.instructor,
        tuple(meeting.groups),
    )


@dataclass
class _TermCalendar:
    groups: list[VirtualEventGroup]
    alias_meetings: list[tuple[str, ScheduledMeeting]]
    instructor_names: dict[str, str]
    course_colors: dict[str, str | None]


def _term_calendar(config: ScheduleConfigRepository, aliases: set[str]) -> _TermCalendar:
    groups = [group for group in _term_event_groups(config) if group.alias in aliases]
    if not groups:
        return _TermCalendar(groups=[], alias_meetings=[], instructor_names={}, course_colors={})
    instructors = config.get_instructors()
    instructor_identities = _instructor_identities_by_group(groups, instructors)
    courses = config.get_courses().courses
    meetings = _calendar_meetings(config, courses)
    alias_meetings: list[tuple[str, ScheduledMeeting]] = []
    seen_meetings: set[tuple[object, ...]] = set()
    for group in groups:
        for meeting in _meetings_for_group(meetings, group, instructor_identities):
            identity = _meeting_identity(meeting)
            if identity in seen_meetings:
                continue
            seen_meetings.add(identity)
            alias_meetings.append((group.alias, meeting))
    return _TermCalendar(
        groups=groups,
        alias_meetings=alias_meetings,
        instructor_names=_instructor_names(instructors),
        course_colors=_course_colors(courses),
    )


def _render_terms(name: str, calendars: list[_TermCalendar]) -> bytes:
    instructor_names: dict[str, str] = {}
    course_colors: dict[str, str | None] = {}
    for calendar in calendars:
        instructor_names |= calendar.instructor_names
        course_colors |= calendar.course_colors
    return render_calendar(
        name,
        [alias_meeting for calendar in calendars for alias_meeting in calendar.alias_meetings],
        instructor_names=instructor_names,
        course_colors=course_colors,
    )


def get_group_ics(configs: list[ScheduleConfigRepository], alias: str) -> bytes:
    """Calendar of one event group with its meetings from every given term."""
    calendars = [_term_calendar(config, {alias}) for config in configs]
    groups = [group for calendar in calendars for group in calendar.groups]
    if not groups:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event group not found")
    return _render_terms(groups[-1].name, calendars)


def get_aliases_ics(configs: list[ScheduleConfigRepository], aliases: list[str]) -> bytes:
    """Export requested groups that are still published, with their meetings from every given term."""
    return _render_terms("Schedule Assistant", [_term_calendar(config, set(aliases)) for config in configs])


def _build_selector_map(sections: SectionsConfig) -> dict[str, set[str]]:
    selector_map: dict[str, set[str]] = {}
    for section in sections.sections:
        for program in section.programs:
            program_groups: set[str] = set(program.groups)
            for track in program.tracks:
                if track.groups:
                    groups = set(track.groups)
                    selector_map[f"@{program.code}/{track.name}"] = groups
                    program_groups.update(groups)
            if program_groups:
                selector_map[f"@{program.code}"] = program_groups
    return selector_map


def _expand_audience(audience: list[str], selector_map: dict[str, set[str]]) -> set[str]:
    expanded: set[str] = set()
    for token in audience:
        if token in selector_map:
            expanded.update(selector_map[token])
        else:
            expanded.add(token)
    return expanded


def _audience_matches_group(audience: list[str], group_code: str, selector_map: dict[str, set[str]]) -> bool:
    return group_code in _expand_audience(audience, selector_map)


def get_my_groups(config: ScheduleConfigRepository, user_email: str) -> list[StudentsGroups]:
    sections = config.get_sections()
    normalized_email = _normalize_email(user_email)
    groups = [
        student_group
        for student_group in sections.students_groups
        if any(_normalize_email(student) == normalized_email for student in student_group.students)
    ]
    groups.sort(key=lambda group: group.code)
    return groups


def get_taught_groups(config: ScheduleConfigRepository, user_email: str) -> list[StudentsGroups]:
    """Student groups in the audience of sessions taught by the instructor with `user_email`, sorted by code."""
    instructor = find_instructor_by_email(config.get_instructors(), user_email)
    if instructor is None:
        return []
    sections = config.get_sections()
    selector_map = _build_selector_map(sections)
    taught_courses = filter_courses_for_instructor(config.get_courses().courses, instructor_identity_values(instructor))
    codes: set[str] = set()
    for course in taught_courses:
        for component in course.components:
            for session in component.sessions or []:
                codes |= _expand_audience(session.audience or component.audience, selector_map)
    by_code = {group.code: group for group in sections.students_groups}
    return [by_code.get(code) or StudentsGroups(code=code) for code in sorted(codes)]


def _filter_courses_for_group(
    courses: list[CourseConfig],
    group_code: str,
    selector_map: dict[str, set[str]],
) -> list[CourseConfig]:
    filtered_courses: list[CourseConfig] = []
    for course in courses:
        filtered_components: list[CourseConfig.Component] = []
        for component in course.components:
            if not component.sessions:
                continue
            matching_sessions = [
                session
                for session in component.sessions
                if _audience_matches_group(session.audience, group_code, selector_map)
            ]
            if not matching_sessions:
                continue
            filtered_components.append(component.model_copy(update={"sessions": matching_sessions}))
        if filtered_components:
            filtered_courses.append(course.model_copy(update={"components": filtered_components}))
    return filtered_courses


def _group_exists(group_code: str, sections: SectionsConfig, selector_map: dict[str, set[str]]) -> bool:
    known_groups = {student_group.code for student_group in sections.students_groups}
    if group_code in known_groups:
        return True
    return any(group_code in groups for groups in selector_map.values())


def get_group_schedule(config: ScheduleConfigRepository, group_code: str) -> CoursesConfig:
    sections = config.get_sections()
    courses = config.get_courses().courses
    selector_map = _build_selector_map(sections)

    if not _group_exists(group_code, sections, selector_map):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")

    return CoursesConfig(courses=_filter_courses_for_group(courses, group_code, selector_map))


def get_instructor_schedule(config: ScheduleConfigRepository, instructor_id: str) -> CoursesConfig:
    instructors = config.get_instructors()
    instructor = find_instructor_by_id(instructors, instructor_id)
    if instructor is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Instructor not found")

    courses = config.get_courses().courses
    return CoursesConfig(
        courses=filter_courses_for_instructor(courses, {_normalize_email(instructor.id)}),
    )


def export_schedule_xlsx(config_repo: ScheduleConfigRepository) -> tuple[bytes, str]:
    return build_schedule_xlsx(config_repo.get_assembled())
