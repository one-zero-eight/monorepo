from fastapi import APIRouter

from src.schedule_assistant.dependencies import ModeratorDep, ScheduleConfigRepoDep
from src.schedule_assistant.modules.bookings import jobs, service
from src.schedule_assistant.modules.bookings.client import BookingClientDep
from src.schedule_assistant.modules.bookings.schemas import (
    BookingJob,
    BookingReview,
    BookJobRequest,
    CancelJobRequest,
    UpdateJobRequest,
)

router = APIRouter(prefix="/bookings", tags=["Bookings"])
term_router = APIRouter(prefix="/terms/{term_id}/bookings", tags=["Bookings"])


@term_router.get("/review")
async def get_booking_review(
    _moderator: ModeratorDep, config_repo: ScheduleConfigRepoDep, *, booking_client: BookingClientDep
) -> BookingReview:
    return await service.get_booking_review(config_repo, booking_client=booking_client)


@term_router.post("/jobs/book")
async def start_book_job(
    moderator: ModeratorDep,
    request: BookJobRequest,
    config_repo: ScheduleConfigRepoDep,
    *,
    booking_client: BookingClientDep,
) -> BookingJob:
    """Book the selected slots in the background. Only one job runs at a time."""
    return await service.start_book_job(config_repo, request, moderator.user.email, booking_client=booking_client)


@term_router.post("/jobs/cancel")
async def start_cancel_job(
    moderator: ModeratorDep,
    request: CancelJobRequest,
    config_repo: ScheduleConfigRepoDep,
    *,
    booking_client: BookingClientDep,
) -> BookingJob:
    """Cancel extra Auto bookings (whole series) in the background. Only one job runs at a time."""
    return await service.start_cancel_job(config_repo, request, moderator.user.email, booking_client=booking_client)


@term_router.post("/jobs/update")
async def start_update_job(
    moderator: ModeratorDep,
    request: UpdateJobRequest,
    config_repo: ScheduleConfigRepoDep,
    *,
    booking_client: BookingClientDep,
) -> BookingJob:
    """Apply reviewed changes to existing Outlook meetings; never cancel or recreate their organizer bookings."""
    return await service.start_update_job(config_repo, request, moderator.user.email, booking_client=booking_client)


@router.get("/jobs/current")
async def get_current_booking_job(_moderator: ModeratorDep) -> BookingJob | None:
    """The latest job, running or finished; None before the first one."""
    return jobs.current_job()


@router.get("/jobs/{job_id}")
async def get_booking_job(_moderator: ModeratorDep, job_id: str) -> BookingJob:
    return service.get_job(job_id)


@router.post("/jobs/{job_id}/stop")
async def stop_booking_job(_moderator: ModeratorDep, job_id: str) -> BookingJob:
    """Stop sending: queued bookings are skipped, the ones already booked stay."""
    return service.stop_job(job_id)


@router.post("/jobs/{job_id}/check")
async def check_booking_job(_moderator: ModeratorDep, job_id: str, *, booking_client: BookingClientDep) -> BookingJob:
    """Read what the rooms did after a finished job: their answers, and whether vacated times are free.

    Rooms answer and apply moves or cancellations minutes after the job. Items wait (`answer: waiting`,
    `release: pending`) until then; 20 minutes after the job ended they become `no_answer` or `held`.
    Call it about once a minute while anything is waiting.
    """
    return await service.check_job(job_id, booking_client=booking_client)
