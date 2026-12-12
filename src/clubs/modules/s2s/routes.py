"""Approved clubs and their owners. Developer keys can only read their own clubs."""

from beanie import PydanticObjectId
from fastapi import APIRouter

from src.clubs.dependencies import ClubsS2SDep, S2SOrOwnerDep
from src.clubs.modules.clubs import service
from src.clubs.modules.clubs.schemas import OwnedClub, PublicClub

router = APIRouter(prefix="/s2s/clubs", tags=["Clubs S2S"])


@router.get("/")
async def list_clubs(_: ClubsS2SDep) -> list[PublicClub]:
    return [service.public_club(club) for club in await service.catalog()]


@router.get("/by-id/{id}")
async def get_club(id: PydanticObjectId, auth: ClubsS2SDep) -> PublicClub:
    auth.audit_target("clubs.by-id", {"club_id": str(id)})
    return service.public_club(await service.by_id(id))


@router.get("/owned-by/{innohassle_id}")
async def get_clubs_owned_by(innohassle_id: str, auth: S2SOrOwnerDep) -> list[OwnedClub]:
    auth.require_owner(innohassle_id)
    auth.audit_target("clubs.owned-by", {"innohassle_id": innohassle_id})
    return await service.owned_by(innohassle_id)
