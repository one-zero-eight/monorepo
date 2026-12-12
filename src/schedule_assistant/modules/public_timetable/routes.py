from fastapi import APIRouter

from src.schedule_assistant.dependencies import PublicOrAiDep, ScheduleConfigRepoDep, require_visible_term
from src.schedule_assistant.modules.public_timetable.schemas import PublicTimetable
from src.schedule_assistant.modules.schedule_config.schemas import PeriodRef

router = APIRouter(prefix="/terms/{term_id}", tags=["Public timetable"])


@router.get("/timetable")
async def get_timetable(auth: PublicOrAiDep, config_repo: ScheduleConfigRepoDep) -> PublicTimetable:
    """Read the timetable of a visible term anonymously, without membership or scheduler-private data."""
    require_visible_term(config_repo, auth)
    config = config_repo.get_assembled()
    timetable = PublicTimetable.model_validate(config)
    for public_course, course in zip(timetable.courses, config.courses, strict=True):
        referenced = {
            session.active.period
            for component in course.components
            for session in component.sessions or []
            if isinstance(session.active, PeriodRef)
        }
        public_course.periods = sorted(referenced) or None
    return timetable
