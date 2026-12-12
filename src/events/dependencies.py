from typing import Annotated

from fastapi import Depends, HTTPException

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserDep, UserJWT
from src.clients.clubs import ClubsClient
from src.events.clubs_client import ClubsDep, list_all_clubs, list_owned_clubs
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


def is_moderator(auth: Auth) -> bool:
    return not auth.via_ai and _email_in_list(auth.user.email, settings.moderator_emails)


def event_viewer(auth: PublicOrAiDep) -> EventViewer | None:
    if auth is None:
        return None
    return EventViewer(innohassle_id=auth.user.uid, email=auth.user.email, is_moderator=is_moderator(auth))


EventViewerDep = Annotated[EventViewer | None, Depends(event_viewer)]


async def resolve_user_roles(auth: Auth, clubs_client: ClubsClient) -> UserRoles:
    user = auth.user
    is_club_moderator = not auth.via_ai and _email_in_list(user.email, settings.club_moderator_emails)
    if is_club_moderator:
        clubs = await list_all_clubs(clubs_client)
    else:
        clubs = await list_owned_clubs(clubs_client, user.uid)
    clubs.sort(key=lambda club: club.title.casefold())
    return UserRoles(
        innohassle_id=user.uid,
        email=user.email,
        is_club_leader=bool(clubs),
        is_event_manager=not auth.via_ai and _email_in_list(user.email, settings.event_manager_emails),
        is_moderator=is_moderator(auth),
        is_club_moderator=is_club_moderator,
        clubs=clubs,
    )


async def get_user_roles(auth: UserDep, clubs_client: ClubsDep) -> UserRoles:
    return await resolve_user_roles(auth, clubs_client)


async def get_ai_roles(auth: UserOrAiDep, clubs_client: ClubsDep) -> UserRoles:
    return await resolve_user_roles(auth, clubs_client)


async def get_optional_ai_roles(auth: PublicOrAiDep, clubs_client: ClubsDep) -> UserRoles | None:
    return await resolve_user_roles(auth, clubs_client) if auth else None


UserRolesDep = Annotated[UserRoles, Depends(get_user_roles)]
AiRolesDep = Annotated[UserRoles, Depends(get_ai_roles)]
OptionalAiRolesDep = Annotated[UserRoles | None, Depends(get_optional_ai_roles)]


async def ensure_moderator(auth: UserDep) -> Auth:
    if not is_moderator(auth):
        raise HTTPException(status_code=403, detail="Only moderators can perform this action")
    return auth


ModeratorDep = Annotated[Auth, Depends(ensure_moderator)]
