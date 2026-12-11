import datetime as dtm
from unittest.mock import AsyncMock, patch

import pytest

from src.schedule_assistant.modules.bookings.client import BookingDTO
from src.schedule_assistant.modules.issues.checker import IssueChecker
from src.schedule_assistant.modules.issues.schemas import IssueTypeEnum, UnbookedIssue
from src.schedule_assistant.modules.schedule_config.schemas import (
    ComponentSessionSeries,
    CourseConfig,
    CoursesConfig,
    SectionConfig,
    SectionsConfig,
    SessionOccurrence,
    StudentsGroups,
    TermConfig,
)
from tests.schedule_assistant.terms import make_term


def _checker(courses: CoursesConfig) -> IssueChecker:
    return IssueChecker(
        courses=courses,
        sections=SectionsConfig(
            sections=[
                SectionConfig(
                    code="core",
                    name="Core",
                    programs=[SectionConfig.SectionProgram(code="BS", name="BS", groups=["G1"])],
                )
            ],
            students_groups=[StudentsGroups(code="G1", estimated_size=10)],
        ),
        term=make_term(
            name="Summer 2026",
            semester=TermConfig.DateRange(
                start_date=dtm.date(2026, 6, 1),
                end_date=dtm.date(2026, 8, 2),
            ),
        ),
        valid_room_ids={"107"},
    )


@pytest.mark.asyncio
async def test_unbooked_issue_when_no_matching_booking() -> None:
    courses = CoursesConfig(
        courses=[
            CourseConfig(
                name="Algorithms",
                section_code="core",
                components=[
                    CourseConfig.Component(
                        tag="lec",
                        audience=["G1"],
                        sessions=[
                            ComponentSessionSeries(
                                audience=["G1"],
                                dates_pattern=[
                                    SessionOccurrence(
                                        date=dtm.date(2026, 6, 8),
                                        start_time=dtm.time(14, 20),
                                        end_time=dtm.time(15, 50),
                                        room="107",
                                    ),
                                ],
                            ),
                        ],
                    ),
                ],
            ),
        ],
    )
    checker = _checker(courses)
    mock_client = AsyncMock()
    mock_client.get_all_bookings.return_value = []
    mock_client.get_auto_bookings.return_value = []

    with patch("src.schedule_assistant.modules.issues.checker.booking_client", mock_client):
        bookings = await checker._load_booking_snapshot(
            start_date=dtm.date(2026, 6, 1),
            end_date=dtm.date(2026, 8, 2),
            now=dtm.datetime(2026, 6, 1, tzinfo=dtm.timezone(dtm.timedelta(hours=3))),
        )
        issues = checker.check_for_unbooked_issue(bookings=bookings)

    assert len(issues) == 1
    assert isinstance(issues[0], UnbookedIssue)
    assert issues[0].issue_type == IssueTypeEnum.UNBOOKED
    assert issues[0].meeting.course_name == "Algorithms"
    assert "нет бронирования" in issues[0].text


@pytest.mark.asyncio
async def test_booking_matches_and_only_foreign_room_event_conflicts(monkeypatch: pytest.MonkeyPatch) -> None:
    courses = CoursesConfig(
        courses=[
            CourseConfig(
                name="Algorithms",
                section_code="core",
                components=[
                    CourseConfig.Component(
                        tag="lec",
                        audience=["G1"],
                        sessions=[
                            ComponentSessionSeries(
                                audience=["G1"],
                                dates_pattern=[
                                    SessionOccurrence(
                                        date=dtm.date(2026, 6, 8),
                                        start_time=dtm.time(14, 20),
                                        end_time=dtm.time(15, 50),
                                        room="107",
                                    ),
                                ],
                            ),
                        ],
                    ),
                ],
            ),
        ],
    )
    checker = _checker(courses)
    mock_client = AsyncMock()
    organizer = BookingDTO.model_validate(
        {
            "room_id": "107",
            "title": "Auto: Algorithms (lec)",
            "start": "2026-06-08T14:20:00+03:00",
            "end": "2026-06-08T15:50:00+03:00",
            "categories": ["Auto", "core", "G1", "Algorithms"],
            "uid": "algorithms-lecture",
            "organizer_mailbox": "bmp@example.org",
            "outlook_booking_id": "organizer-lecture",
        }
    )
    room_copy = organizer.model_copy(update={"outlook_booking_id": None, "categories": None, "source": "room"})
    other = room_copy.model_copy(update={"uid": "another-meeting", "title": "External meeting"})
    mock_client.get_all_bookings.return_value = [room_copy, other]
    mock_client.get_auto_bookings.return_value = [organizer]
    monkeypatch.setattr(
        "src.schedule_assistant.modules.issues.checker.utcnow", lambda: dtm.datetime(2026, 6, 1, tzinfo=dtm.UTC)
    )

    with patch("src.schedule_assistant.modules.issues.checker.booking_client", mock_client):
        bookings = await checker._load_booking_snapshot(
            start_date=dtm.date(2026, 6, 1),
            end_date=dtm.date(2026, 8, 2),
            now=dtm.datetime(2026, 6, 1, tzinfo=dtm.timezone(dtm.timedelta(hours=3))),
        )
        unbooked = checker.check_for_unbooked_issue(bookings=bookings)
        conflicts = checker.check_for_outlook_issue(bookings=bookings)

    assert unbooked == []
    [conflict] = conflicts
    assert conflict.outlook_event_title == "External meeting"
    assert conflict.outlook_info == [other]
