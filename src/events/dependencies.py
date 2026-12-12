from typing import Annotated

from fastapi import Depends, HTTPException

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserClaims, UserJWT
from src.dependencies import INH_TOKEN_AUTH
from src.events.clubs_client import clubs_client
from src.events.config import settings
from src.events.schemas import EventViewer, UserRoles

User = UserJWT()
AiTools = ServiceJWT("events/ai-tools", act_sub="uid")
S2S = ServiceJWT("events/s2s", act_sub="all")

PublicAuthDep = Annotated[Auth | None, Depends(Accept(User, NoToken()))]
UserOrAiAuthDep = Annotated[Auth, Depends(Accept(User, AiTools))]
OptionalAiAuthDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]
EventsS2SDep = Annotated[Auth, Depends(Accept(S2S))]


def current_actor(auth: UserOrAiAuthDep) -> UserClaims:
    return auth.user


UserOrAiDep = Annotated[UserClaims, Depends(current_actor)]


def _email_in_list(email: str, emails: list[str]) -> bool:
    normalized = email.casefold()
    return any(entry.casefold() == normalized for entry in emails)


def event_viewer(auth: OptionalAiAuthDep) -> EventViewer | None:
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


async def get_user_roles(auth: INH_TOKEN_AUTH) -> UserRoles:
    return await resolve_user_roles(auth)


async def get_ai_roles(auth: UserOrAiAuthDep) -> UserRoles:
    return await resolve_user_roles(auth.user, delegated=auth.caller is not None)


async def get_optional_ai_roles(auth: OptionalAiAuthDep) -> UserRoles | None:
    return await resolve_user_roles(auth.user, delegated=auth.caller is not None) if auth is not None else None


AiRolesDep = Annotated[UserRoles, Depends(get_ai_roles)]
OptionalAiRolesDep = Annotated[UserRoles | None, Depends(get_optional_ai_roles)]


ROLES = Annotated[UserRoles, Depends(get_user_roles)]
"Roles of the current user: club leader / event manager / moderator (roles sum up)"


async def ensure_moderator(auth: INH_TOKEN_AUTH) -> UserClaims:
    if not _email_in_list(auth.email, settings.moderator_emails):
        raise HTTPException(status_code=403, detail="Only moderators can perform this action")
    return auth


MODERATOR_AUTH = Annotated[UserClaims, Depends(ensure_moderator)]
