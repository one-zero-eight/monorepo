import datetime as dtm

from fastapi import APIRouter, HTTPException, status
from sqlalchemy.orm import Session

from src.schedule_assistant.dependencies import (
    ModeratorDep,
    PreferenceInviteRepoDep,
    ScheduleConfigRepoDep,
    SessionDep,
    VerifyTokenDep,
)
from src.schedule_assistant.modules.instructor_preferences.repository import PreferenceInviteRepository
from src.schedule_assistant.modules.instructor_preferences.schemas import (
    InstructorPreferenceForm,
    InstructorPreferenceUpdate,
    PreferenceShareLinkResponse,
)
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from src.schedule_assistant.modules.schedule_config.schemas import InstructorConfig, InstructorSlotPreferenceEntry
from src.schedule_assistant.modules.schedule_config.validation import validate_instructors
from src.schedule_assistant.modules.schedule_config.visibility import find_instructor_by_email
from src.schedule_assistant.modules.solver.instructor_preferences import validate_instructor_slot_preferences

router = APIRouter(prefix="/instructor-preferences", tags=["Instructor Preferences"])
term_router = APIRouter(prefix="/terms/{term_id}/instructor-preferences", tags=["Instructor Preferences"])


def _preference_form(
    config_repo: ScheduleConfigRepository,
    instructor: InstructorConfig.Instructor,
) -> InstructorPreferenceForm:
    term = config_repo.get_term()
    if term is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Term is not configured")
    return InstructorPreferenceForm(
        term_id=config_repo.term_id,
        instructor_id=instructor.id,
        instructor_name=instructor.name_ru or instructor.name_en or instructor.email or instructor.id,
        email=instructor.email,
        term=term,
        slot_preferences=list(instructor.slot_preferences),
    )


def _save_slot_preferences(
    config_repo: ScheduleConfigRepository,
    instructor: InstructorConfig.Instructor,
    slot_preferences: list[InstructorSlotPreferenceEntry],
) -> InstructorConfig.Instructor:
    term = config_repo.get_term()
    if term is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Term is not configured")

    updated = instructor.model_copy(update={"slot_preferences": slot_preferences})
    preference_errors = validate_instructor_slot_preferences(updated, term)
    if preference_errors:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=preference_errors)

    instructors = InstructorConfig(instructors=[updated])
    validation_errors = validate_instructors(instructors, term=term)
    if validation_errors:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=validation_errors)

    saved, _revision = config_repo.update_instructor(
        instructor.id,
        updated,
    )
    return saved


def _instructor_for_invite_key(
    session: Session,
    invites: PreferenceInviteRepository,
    token: str,
) -> tuple[ScheduleConfigRepository, InstructorConfig.Instructor]:
    """The config of the invite's term and its instructor; invites are bound to one term."""
    invite = invites.get_active_by_key(token)
    if invite is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invalid or expired preference link",
        )
    config_repo = ScheduleConfigRepository(session, invite.term_id)
    instructor = config_repo.get_instructor(invite.instructor_id)
    if instructor is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Instructor not found")
    return config_repo, instructor


@term_router.get("/me")
async def get_my_preferences(
    user_and_token: VerifyTokenDep, config_repo: ScheduleConfigRepoDep
) -> InstructorPreferenceForm:
    """Preference form of the caller's own instructor profile, also in hidden terms where preferences are gathered."""
    user, _token = user_and_token
    instructor = find_instructor_by_email(
        config_repo.get_instructors(),
        user.email,
    )
    if instructor is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No instructor profile matches your email",
        )
    return _preference_form(config_repo, instructor)


@term_router.put("/me")
async def update_my_preferences(
    user_and_token: VerifyTokenDep,
    body: InstructorPreferenceUpdate,
    config_repo: ScheduleConfigRepoDep,
) -> InstructorPreferenceForm:
    user, _token = user_and_token
    instructor = find_instructor_by_email(
        config_repo.get_instructors(),
        user.email,
    )
    if instructor is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No instructor profile matches your email",
        )
    saved = _save_slot_preferences(
        config_repo,
        instructor,
        body.slot_preferences,
    )
    return _preference_form(config_repo, saved)


@term_router.post("/{instructor_id:path}/share-link")
async def create_preference_share_link(
    instructor_id: str,
    moderator: ModeratorDep,
    config_repo: ScheduleConfigRepoDep,
    invites: PreferenceInviteRepoDep,
) -> PreferenceShareLinkResponse:
    instructor = config_repo.get_instructor(instructor_id)
    if instructor is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Instructor not found: {instructor_id!r}")

    user, _tok = moderator
    invite = invites.get_or_create_for_instructor(
        config_repo.term_id,
        instructor.id,
        created_by=user.email,
    )
    expires_at = invite.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=dtm.UTC)
    return PreferenceShareLinkResponse(token=invite.key, expires_at=expires_at)


@router.get("/link/{token}")
async def get_preferences_by_token(
    token: str, session: SessionDep, invites: PreferenceInviteRepoDep
) -> InstructorPreferenceForm:
    """Preference form of the invite's term, even while the term is hidden."""
    return _preference_form(*_instructor_for_invite_key(session, invites, token))


@router.put("/link/{token}")
async def update_preferences_by_token(
    token: str,
    body: InstructorPreferenceUpdate,
    session: SessionDep,
    invites: PreferenceInviteRepoDep,
) -> InstructorPreferenceForm:
    config_repo, instructor = _instructor_for_invite_key(session, invites, token)
    saved = _save_slot_preferences(
        config_repo,
        instructor,
        body.slot_preferences,
    )
    return _preference_form(config_repo, saved)
