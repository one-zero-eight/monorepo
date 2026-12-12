"""Shared catalog/ownership reads and explicit public vs user-private projections."""

from beanie import PydanticObjectId
from fastapi import HTTPException

from src.auth import Auth
from src.clubs.modules.clubs import clubs_repo
from src.clubs.modules.clubs.schemas import ClubView, OwnedClub, PublicClub
from src.clubs.modules.users import users_repo
from src.clubs.mongo import Club, UserRole


def public_club(club: Club | ClubView) -> PublicClub:
    return PublicClub(**{name: getattr(club, name) for name in PublicClub.model_fields})


async def is_user_admin(auth: Auth | None) -> bool:
    if auth is None or auth.has_scope("clubs/ai-tools"):
        return False
    user = await users_repo.read_by_innohassle_id(auth.user.uid)
    return bool(user and user.role == UserRole.ADMIN)


def club_view(club: Club, auth: Auth | None, *, is_admin: bool) -> ClubView:
    can_read_pending = (
        auth is not None
        and not auth.has_scope("clubs/ai-tools")
        and (is_admin or club.leader_innohassle_id == auth.user.uid)
    )
    return ClubView(
        **public_club(club).model_dump(),
        pending_update=club.pending_update if can_read_pending else None,
    )


async def catalog(auth: Auth | None = None) -> list[ClubView]:
    clubs = await clubs_repo.read_all()
    is_admin = await is_user_admin(auth)
    return [club_view(club, auth, is_admin=is_admin) for club in clubs]


async def by_id(id: PydanticObjectId, auth: Auth | None = None) -> ClubView:
    club = await clubs_repo.read(id)
    if club is None:
        raise HTTPException(404, "Club not found")
    return club_view(club, auth, is_admin=await is_user_admin(auth))


async def by_slug(slug: str, auth: Auth | None = None) -> ClubView:
    club = await clubs_repo.read_by_slug(slug)
    if club is None:
        raise HTTPException(404, "Club not found")
    return club_view(club, auth, is_admin=await is_user_admin(auth))


async def owned_by(innohassle_id: str) -> list[OwnedClub]:
    clubs = await clubs_repo.read_by_leader_innohassle_id(innohassle_id)
    return [OwnedClub(club_id=str(club.id), title=club.title) for club in clubs]
