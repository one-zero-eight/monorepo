from typing import Annotated

from fastapi import Depends, HTTPException

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserClaims, UserDep, UserJWT
from src.events.clubs_client import clubs_client
from src.events.config import settings
from src.events.schemas import EventViewer, UserRoles

User = UserJWT()
AiTools = ServiceJWT("events/ai-tools", act_sub="uid")
S2S = ServiceJWT("events/s2s", act_sub="all")

UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]
PublicOrAiDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]
S2SDep = Annotated[Auth, Depends(Accept(S2S))]


def _email_in_list(email: str, emails: list[str]) -> bool:
    normalized = email.casefold()
    return any(entry.casefold() == normalized for entry in emails)


def event_viewer(auth: PublicOrAiDep) -> EventViewer | None:
    if auth is None:
        return None
    return EventViewer(innohassle_id=auth.user.uid, email=auth.user.email, can_view_private_fields=auth.caller is None)


EventViewerDep = Annotated[EventViewer | None, Depends(event_viewer)]


async def resolve_user_roles(auth: UserClaims, *, delegated: bool = False) -> UserRoles:
    is_club_moderator = _email_in_list(auth.email, settings.club_moderator_emails)
    if is_club_moderator:
        clubs = await clubs_client.list_all_clubs()
    else:
        clubs = await clubs_client.list_owned_clubs(auth.uid)
    clubs.sort(key=lambda club: club.title.casefold())
    return UserRoles(
        innohassle_id=auth.uid,
        email=auth.email,
        can_submit_drafts=not delegated,
        can_view_private_fields=not delegated,
        is_club_leader=bool(clubs),
        is_event_manager=_email_in_list(auth.email, settings.event_manager_emails),
        is_moderator=_email_in_list(auth.email, settings.moderator_emails),
        is_club_moderator=is_club_moderator,
        clubs=clubs,
    )


async def get_user_roles(auth: UserDep) -> UserRoles:
    return await resolve_user_roles(auth.user)


async def get_ai_roles(auth: UserOrAiDep) -> UserRoles:
    return await resolve_user_roles(auth.user, delegated=auth.caller is not None)


async def get_optional_ai_roles(auth: PublicOrAiDep) -> UserRoles | None:
    return await resolve_user_roles(auth.user, delegated=auth.caller is not None) if auth is not None else None


AiRolesDep = Annotated[UserRoles, Depends(get_ai_roles)]
OptionalAiRolesDep = Annotated[UserRoles | None, Depends(get_optional_ai_roles)]


ROLES = Annotated[UserRoles, Depends(get_user_roles)]
"Roles of the current user: club leader / event manager / moderator (roles sum up)"


async def ensure_moderator(auth: UserDep) -> UserClaims:
    if not _email_in_list(auth.user.email, settings.moderator_emails):
        raise HTTPException(status_code=403, detail="Only moderators can perform this action")
    return auth.user


MODERATOR_AUTH = Annotated[UserClaims, Depends(ensure_moderator)]
