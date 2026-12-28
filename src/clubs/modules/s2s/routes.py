"""Approved clubs for other services."""

from beanie import PydanticObjectId
from fastapi import APIRouter, HTTPException

from src.clubs.dependencies import S2SDep
from src.clubs.modules.clubs import clubs_repo
from src.clubs.modules.clubs.schemas import PublicClub

router = APIRouter(prefix="/s2s/clubs", tags=["Clubs S2S"])


@router.get("/")
async def list_clubs(_: S2SDep) -> list[PublicClub]:
    return [PublicClub.model_validate(club, from_attributes=True) for club in await clubs_repo.read_all()]


@router.get("/by-id/{id}")
async def get_club(id: PydanticObjectId, _: S2SDep) -> PublicClub:
    club = await clubs_repo.read(id)
    if club is None:
        raise HTTPException(404, "Club not found")
    return PublicClub.model_validate(club, from_attributes=True)
