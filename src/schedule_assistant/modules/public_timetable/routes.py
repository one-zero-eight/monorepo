from fastapi import APIRouter

from src.schedule_assistant.dependencies import ScheduleConfigRepoDep
from src.schedule_assistant.modules.public_timetable.schemas import PublicTimetable

router = APIRouter(tags=["Public timetable"])


@router.get("/timetable")
async def get_timetable(config_repo: ScheduleConfigRepoDep) -> PublicTimetable:
    """Read the timetable anonymously, without membership or scheduler-private data."""
    config = config_repo.get_assembled()
    timetable = PublicTimetable.model_validate(config)
    for public_course, course in zip(timetable.courses, config.courses, strict=True):
        public_course.blocks = (
            sorted(
                {
                    session.block_id
                    for component in course.components
                    for session in component.sessions or []
                    if session.block_id is not None
                }
            )
            or None
        )
    return timetable
