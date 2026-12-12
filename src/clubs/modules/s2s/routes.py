"""Approved clubs and their owners. Developer keys can only read their own clubs."""

from beanie import PydanticObjectId
from fastapi import APIRouter, HTTPException

from src.clubs.dependencies import ClubsS2SDep, S2SOrOwnerDep
from src.clubs.modules.clubs import clubs_repo
from src.clubs.modules.clubs.schemas import OwnedClub, PublicClub

router = APIRouter(prefix="/s2s/clubs", tags=["Clubs S2S"])


@router.get("/")
async def list_clubs(_: ClubsS2SDep) -> list[PublicClub]:
    return [PublicClub.model_validate(club, from_attributes=True) for club in await clubs_repo.read_all()]


@router.get("/by-id/{id}")
async def get_club(id: PydanticObjectId, _: ClubsS2SDep) -> PublicClub:
    club = await clubs_repo.read(id)
    if club is None:
        raise HTTPException(404, "Club not found")
    return PublicClub.model_validate(club, from_attributes=True)


@router.get("/owned-by/{innohassle_id}")
async def get_clubs_owned_by(innohassle_id: str, auth: S2SOrOwnerDep) -> list[OwnedClub]:
    auth.require_owner(innohassle_id)
    clubs = await clubs_repo.read_by_leader_innohassle_id(innohassle_id)
    return [OwnedClub(club_id=str(club.id), title=club.title) for club in clubs]
