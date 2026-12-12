from typing import Annotated

from beanie import PydanticObjectId
from fastapi import Depends, HTTPException

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserDep, UserJWT
from src.clubs.modules.clubs import clubs_repo
from src.clubs.modules.users import users_repo
from src.clubs.mongo import Club, UserRole
from src.logging_ import logger

User = UserJWT()
AiTools = ServiceJWT("clubs/ai-tools", act_sub="uid")
S2S = ServiceJWT("clubs/s2s", act_sub="all")
DevS2S = ServiceJWT("clubs/s2s", act_sub="uid")

PublicOrAiDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]
S2SDep = Annotated[Auth, Depends(Accept(S2S))]
S2SOrDevDep = Annotated[Auth, Depends(Accept(S2S, DevS2S))]


def catalog_viewer_id(auth: PublicOrAiDep) -> str | None:
    # Only a direct user session can preview changes as a leader or administrator.
    return auth.user.uid if auth and not auth.via_ai else None


CatalogViewerIdDep = Annotated[str | None, Depends(catalog_viewer_id)]


async def ensure_clubs_admin(auth: UserDep) -> Auth:
    clubs_user = await users_repo.read_by_innohassle_id(auth.user.uid)
    if not clubs_user or clubs_user.role != UserRole.ADMIN:
        logger.warning(
            f"User {auth.user.uid} ({auth.user.email}) is not an admin in clubs service, but tried to access admin-only endpoint"
        )
        raise HTTPException(status_code=403, detail="You are not an admin in clubs service")
    return auth


async def ensure_club_leader_or_admin(id: PydanticObjectId, auth: UserDep) -> Club:
    club = await clubs_repo.read(id)
    if not club:
        raise HTTPException(status_code=404, detail="Club not found")

    clubs_user = await users_repo.read_by_innohassle_id(auth.user.uid)
    if clubs_user and clubs_user.role == UserRole.ADMIN:
        return club

    if club.leader_innohassle_id == auth.user.uid:
        return club

    logger.warning(
        f"User {auth.user.uid} ({auth.user.email}) is not a leader or admin for club {id}, but tried to upload description image"
    )
    raise HTTPException(status_code=403, detail="Only club leader or admin can upload description images")


ClubsAdminDep = Annotated[Auth, Depends(ensure_clubs_admin)]
ClubLeaderOrAdminDep = Annotated[Club, Depends(ensure_club_leader_or_admin)]
