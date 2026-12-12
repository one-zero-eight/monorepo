from fastapi import APIRouter

from src.logging_ import logger
from src.schedule_assistant.dependencies import ReadableScheduleConfigRepoDep
from src.schedule_assistant.modules.bookings.client import BookingClientDep
from src.schedule_assistant.modules.issues import service
from src.schedule_assistant.modules.issues.schemas import CheckParameters, CheckResults

router = APIRouter(prefix="/terms/{term_id}/issues", tags=["Issues"])


@router.post(
    "/check",
    responses={
        200: {"description": "Schedule issues"},
        401: {"description": "Invalid token OR no credentials provided"},
    },
)
async def check_schedule_issues(
    params: CheckParameters,
    config_repo: ReadableScheduleConfigRepoDep,
    *,
    booking_client: BookingClientDep,
) -> CheckResults:
    logger.info(f"Checking schedule issues with options: {params}")
    return await service.check_schedule_issues(config_repo, params, booking_client=booking_client)
