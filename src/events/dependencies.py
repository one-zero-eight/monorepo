from typing import Annotated

from fastapi import Depends, HTTPException

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserDep, UserJWT
from src.clients.clubs import ClubsClient
from src.events.clubs_client import list_all_clubs
from src.events.config import settings
from src.events.schemas import EventViewer, OwnedClub, UserRoles
from src.events.service import managed_club_ids

User = UserJWT()
AiTools = ServiceJWT("events/ai-tools", act_sub="uid")
S2S = ServiceJWT("events/s2s", act_sub="all")

UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]
PublicOrAiDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]
S2SDep = Annotated[Auth, Depends(Accept(S2S))]
PublicOrS2SDep = Annotated[Auth | None, Depends(Accept(User, S2S, NoToken()))]


def event_viewer(auth: Auth) -> EventViewer:
    return EventViewer(
        innohassle_id=auth.user.uid,
        email=auth.user.email,
        is_moderator=auth.has_role(settings.moderator_emails),
        is_club_moderator=auth.has_role(settings.club_moderator_emails),
    )


async def resolve_user_roles(auth: Auth, clubs_client: ClubsClient) -> UserRoles:
    viewer = event_viewer(auth)
    catalog = await list_all_clubs(clubs_client)
    clubs = [OwnedClub(club_id=club_id, title=catalog[club_id].title) for club_id in managed_club_ids(viewer, catalog)]
    clubs.sort(key=lambda club: club.title.casefold())
    return UserRoles(
        **viewer.model_dump(),
        is_club_leader=bool(clubs),
        is_event_manager=auth.has_role(settings.event_manager_emails),
        clubs=clubs,
    )


async def ensure_moderator(auth: UserDep) -> Auth:
    if not auth.has_role(settings.moderator_emails):
        raise HTTPException(status_code=403, detail="Only moderators can perform this action")
    return auth


ModeratorDep = Annotated[Auth, Depends(ensure_moderator)]
