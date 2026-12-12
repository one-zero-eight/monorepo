"""Look up event hosts and the clubs a user manages."""

from typing import Annotated

from fastapi import Depends, Request

from src.clients.clubs import ClubsClient, PublicClub
from src.events.schemas import OwnedClub


async def get_clubs_client(request: Request) -> ClubsClient:
    return request.app.state.clubs


ClubsDep = Annotated[ClubsClient, Depends(get_clubs_client)]


async def list_owned_clubs(client: ClubsClient, innohassle_id: str) -> list[OwnedClub]:
    clubs = await client.clubs_s2s_get_clubs_owned_by(innohassle_id)
    return [OwnedClub(club_id=club.club_id, title=club.title) for club in clubs]


async def list_all_clubs(client: ClubsClient) -> dict[str, PublicClub]:
    return {str(club.id): club for club in await client.clubs_s2s_list_clubs()}
