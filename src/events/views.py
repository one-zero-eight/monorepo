"""Response builders with per-role visibility rules."""

from src.auth import UserClaims
from src.events.config import settings
from src.events.mongo import Event, EventData, PublicEvent, Submission, SubmissionData
from src.events.schemas import (
    DraftDataOut,
    DraftListItem,
    DraftOut,
    EventDataOut,
    EventDataSummary,
    EventListData,
    EventListItem,
    EventOut,
    PublicHost,
    SubmissionDataOut,
    SubmissionDataSummary,
    SubmissionDetail,
    SubmissionListItem,
    SubmissionOut,
    SubmissionSummary,
    UserRoles,
)
from src.events.service import (
    can_be_restored_from,
    can_edit_draft,
    draft_status,
    eligibility_reasons,
    pick_event_name,
    resolve_location,
    resolve_optional_location,
    submission_status,
)


def _draft_data_out(data: EventData) -> DraftDataOut:
    return DraftDataOut(
        starts_at=data.starts_at,
        image_id=data.image_id,
        location=resolve_optional_location(data.location),
        locales=data.locales,
        hosts=list(data.hosts),
        duration_hours=data.duration_hours,
        enrollment=data.enrollment,
        links=list(data.links),
    )


def _summarize_draft_data(data: EventData) -> EventDataSummary:
    return EventDataSummary(
        starts_at=data.starts_at,
        image_id=data.image_id,
        location=resolve_optional_location(data.location),
        name=pick_event_name(data.locales),
        hosts=list(data.hosts),
        duration_hours=data.duration_hours,
        enrollment=data.enrollment,
    )


def _submission_data_out(data: SubmissionData) -> SubmissionDataOut:
    return SubmissionDataOut(
        starts_at=data.starts_at,
        image_id=data.image_id,
        location=resolve_location(data.location),
        locales=data.locales,
        hosts=list(data.hosts),
        duration_hours=data.duration_hours,
        enrollment=data.enrollment,
        links=list(data.links),
    )


def _summarize_submission_data(data: SubmissionData) -> SubmissionDataSummary:
    return SubmissionDataSummary(
        starts_at=data.starts_at,
        image_id=data.image_id,
        location=resolve_location(data.location),
        name=pick_event_name(data.locales),
        hosts=list(data.hosts),
        duration_hours=data.duration_hours,
        enrollment=data.enrollment,
    )


def _event_data_out(data: SubmissionData, hosts: list[PublicHost]) -> EventDataOut:
    return EventDataOut(
        starts_at=data.starts_at,
        image_id=data.image_id,
        location=resolve_location(data.location),
        locales=data.locales,
        hosts=hosts,
        duration_hours=data.duration_hours,
        enrollment=data.enrollment,
        links=list(data.links),
    )


def _event_list_data(data: SubmissionData, hosts: list[PublicHost]) -> EventListData:
    return EventListData(
        starts_at=data.starts_at,
        image_id=data.image_id,
        location=resolve_location(data.location),
        name=pick_event_name(data.locales),
        hosts=hosts,
        duration_hours=data.duration_hours,
        enrollment=data.enrollment,
    )


def build_draft_out(event: Event, roles: UserRoles, *, ai_only: bool = False) -> DraftOut:
    reasons = eligibility_reasons(event, roles)
    if ai_only:
        reasons.append("AI profile cannot submit drafts")
    feedback = None
    if event.submission is not None and event.submission.moderation.feedback is not None:
        feedback = event.submission.moderation.feedback
    return DraftOut(
        id=event.id,
        creator_id=event.creator_id,
        status=draft_status(event),
        has_public=event.public is not None,
        can_be_restored_from=can_be_restored_from(event),
        revision=event.draft.revision,
        data=_draft_data_out(event.draft.data),
        invitations=list(event.invitations),
        can_edit=can_edit_draft(event, roles),
        can_submit=not reasons,
        cannot_submit_reasons=reasons,
        feedback=feedback,
    )


def build_draft_list_item(event: Event, invited_by: str | None = None) -> DraftListItem:
    return DraftListItem(
        id=event.id,
        creator_id=event.creator_id,
        status=draft_status(event),
        revision=event.draft.revision,
        data=_summarize_draft_data(event.draft.data),
        invited_by=invited_by,
    )


def build_submission_out(event: Event, submission: Submission) -> SubmissionOut:
    return SubmissionOut(
        id=event.id,
        creator_id=event.creator_id,
        status=submission_status(event),
        submission=SubmissionDetail(
            revision=submission.revision,
            submitted_at=submission.submitted_at,
            moderation=submission.moderation,
            data=_submission_data_out(submission.data),
        ),
    )


def build_submission_list_item(event: Event, submission: Submission) -> SubmissionListItem:
    return SubmissionListItem(
        id=event.id,
        creator_id=event.creator_id,
        status=submission_status(event),
        submission=SubmissionSummary(
            revision=submission.revision,
            submitted_at=submission.submitted_at,
            moderation=submission.moderation,
            data=_summarize_submission_data(submission.data),
        ),
    )


def _is_moderator(auth: UserClaims | None) -> bool:
    return auth is not None and auth.email in settings.moderator_emails


def _is_author(event: Event, auth: UserClaims | None) -> bool:
    return auth is not None and auth.uid == event.creator_id


def build_event_out(
    event: Event,
    public: PublicEvent,
    auth: UserClaims | None,
    hosts: list[PublicHost],
    roles: UserRoles | None = None,
    *,
    ai_only: bool = False,
) -> EventOut:
    out = EventOut(
        id=event.id,
        creator_id=event.creator_id,
        data=_event_data_out(public.data, hosts),
        enrolled_count=len(public.enrolled_emails),
        can_edit_draft=can_edit_draft(event, roles) if roles is not None else False,
    )
    if auth is not None:
        out.enrolled = auth.email in public.enrolled_emails
        if not ai_only:
            out.enrolled_emails = list(public.enrolled_emails)
    if not ai_only and (_is_author(event, auth) or _is_moderator(auth)):
        out.revision = public.revision
        out.approved_at = public.approved_at
    if not ai_only and _is_moderator(auth):
        out.approved_by = public.approved_by
    return out


def build_event_list_item(
    event: Event,
    public: PublicEvent,
    auth: UserClaims | None,
    hosts: list[PublicHost],
    *,
    ai_only: bool = False,
) -> EventListItem:
    item = EventListItem(
        id=event.id,
        creator_id=event.creator_id,
        data=_event_list_data(public.data, hosts),
        enrolled_count=len(public.enrolled_emails),
    )
    if auth is not None:
        item.enrolled = auth.email in public.enrolled_emails
    if not ai_only and (_is_author(event, auth) or _is_moderator(auth)):
        item.revision = public.revision
        item.approved_at = public.approved_at
    if not ai_only and _is_moderator(auth):
        item.approved_by = public.approved_by
    return item
