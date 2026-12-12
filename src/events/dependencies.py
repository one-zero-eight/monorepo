from typing import Annotated

from fastapi import Depends, HTTPException

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserDep, UserJWT
from src.clients.clubs import ClubsClient
from src.events.clubs_client import list_all_clubs, list_owned_clubs
from src.events.config import settings
from src.events.schemas import EventViewer, OwnedClub, UserRoles

User = UserJWT()
AiTools = ServiceJWT("events/ai-tools", act_sub="uid")
S2S = ServiceJWT("events/s2s", act_sub="all")

UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]
PublicOrAiDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]
S2SDep = Annotated[Auth, Depends(Accept(S2S))]
PublicOrS2SDep = Annotated[Auth | None, Depends(Accept(User, S2S, NoToken()))]


def event_viewer(auth: Auth | None) -> EventViewer | None:
    if auth is None:
        return None
    return EventViewer(
        innohassle_id=auth.user.uid,
        email=auth.user.email,
        is_moderator=auth.has_role(settings.moderator_emails),
        is_club_moderator=auth.has_role(settings.club_moderator_emails),
    )


async def resolve_user_roles(auth: Auth, clubs_client: ClubsClient) -> UserRoles:
    user = auth.user
    is_club_moderator = auth.has_role(settings.club_moderator_emails)
    if is_club_moderator:
        catalog = await list_all_clubs(clubs_client)
        clubs = [OwnedClub(club_id=club_id, title=club.title) for club_id, club in catalog.items()]
    else:
        clubs = await list_owned_clubs(clubs_client, user.uid)
    clubs.sort(key=lambda club: club.title.casefold())
    return UserRoles(
        innohassle_id=user.uid,
        email=user.email,
        is_club_leader=bool(clubs),
        is_event_manager=auth.has_role(settings.event_manager_emails),
        is_moderator=auth.has_role(settings.moderator_emails),
        is_club_moderator=is_club_moderator,
        clubs=clubs,
    )


async def ensure_moderator(auth: UserDep) -> Auth:
    if not auth.has_role(settings.moderator_emails):
        raise HTTPException(status_code=403, detail="Only moderators can perform this action")
    return auth


ModeratorDep = Annotated[Auth, Depends(ensure_moderator)]
