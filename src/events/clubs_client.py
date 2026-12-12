"""Look up event hosts and the clubs a user manages."""

import asyncio
from typing import Annotated

from fastapi import Depends, Request

from src.clients.clubs import ApiError, ClubsClient
from src.common_pydantic import BaseSchema
from src.events.schemas import OwnedClub


async def get_clubs_client(request: Request) -> ClubsClient:
    return request.app.state.clubs


ClubsDep = Annotated[ClubsClient, Depends(get_clubs_client)]


class ClubInfo(BaseSchema):
    id: str
    title: str
    slug: str


async def list_owned_clubs(client: ClubsClient, innohassle_id: str) -> list[OwnedClub]:
    clubs = await client.get_clubs_owned_by_s2s_clubs_owned_by__innohassle_id__get(innohassle_id)
    return [OwnedClub(club_id=club.club_id, title=club.title) for club in clubs]


async def list_all_clubs(client: ClubsClient) -> list[OwnedClub]:
    clubs = await client.list_clubs_s2s_clubs__get()
    return [OwnedClub(club_id=str(club.id), title=club.title) for club in clubs]


async def get_clubs(client: ClubsClient, club_ids: set[str]) -> dict[str, ClubInfo]:
    """Fetch clubs by id; omitted ids were not found (404)."""
    if not club_ids:
        return {}

    async def fetch(club_id: str) -> tuple[str, ClubInfo | None]:
        try:
            club = await client.get_club_s2s_clubs_by_id__id__get(club_id)
        except ApiError as error:
            if error.status_code == 404:
                return club_id, None
            raise
        return club_id, ClubInfo(id=str(club.id), title=club.title, slug=club.slug)

    pairs = await asyncio.gather(*(fetch(club_id) for club_id in club_ids))
    return {club_id: club for club_id, club in pairs if club is not None}
