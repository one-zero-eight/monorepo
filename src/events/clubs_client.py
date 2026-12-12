"""Clubs S2S adapter: process Accounts credential, explicit targets and public host DTOs."""

import asyncio

import httpx

from src.auth.service_to_service import ServiceToServiceAuth
from src.clients.clubs import ApiError
from src.clients.clubs import ClubsClient as GeneratedClubsClient
from src.common_config import ServiceToServiceSettings
from src.common_pydantic import BaseSchema
from src.events.config import settings
from src.events.schemas import OwnedClub
from src.inh_accounts_sdk import InNoHassleAccounts


class ClubInfo(BaseSchema):
    id: str
    title: str
    slug: str


class ClubsClient:
    def __init__(self, integration: ServiceToServiceSettings) -> None:
        self.integration = integration
        self._http: httpx.AsyncClient | None = None
        self._client: GeneratedClubsClient | None = None

    def start(self, accounts: InNoHassleAccounts, *, http: httpx.AsyncClient | None = None) -> None:
        auth = ServiceToServiceAuth(accounts, self.integration, audience="clubs")
        self._http = http if http is not None else httpx.AsyncClient()
        self._http.auth = auth
        self._client = GeneratedClubsClient(self._http, auth.api_url)

    def client(self) -> GeneratedClubsClient:
        if self._client is None:
            raise RuntimeError("GeneratedClubsClient has not been started")
        return self._client

    async def aclose(self) -> None:
        if self._http is not None:
            self._client = None
            http, self._http = self._http, None
            await http.aclose()

    async def list_owned_clubs(self, innohassle_id: str) -> list[OwnedClub]:
        clubs = await self.client().get_clubs_owned_by_s2s_clubs_owned_by__innohassle_id__get(innohassle_id)
        return [OwnedClub(club_id=club.club_id, title=club.title) for club in clubs]

    async def list_all_clubs(self) -> list[OwnedClub]:
        clubs = await self.client().list_clubs_s2s_clubs__get()
        return [OwnedClub(club_id=str(club.id), title=club.title) for club in clubs]

    async def get_clubs(self, club_ids: set[str]) -> dict[str, ClubInfo]:
        """Fetch clubs by id; omitted ids were not found (404)."""
        if not club_ids:
            return {}

        async def fetch(club_id: str) -> tuple[str, ClubInfo | None]:
            try:
                club = await self.client().get_club_s2s_clubs_by_id__id__get(club_id)
            except ApiError as error:
                if error.status_code == 404:
                    return club_id, None
                raise
            return club_id, ClubInfo(id=str(club.id), title=club.title, slug=club.slug)

        pairs = await asyncio.gather(*(fetch(club_id) for club_id in club_ids))
        return {club_id: club for club_id, club in pairs if club is not None}


clubs_client = ClubsClient(settings.clubs_integration)
