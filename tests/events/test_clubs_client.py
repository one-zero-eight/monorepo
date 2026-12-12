from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
import respx
from pydantic import SecretStr

from src.auth.service_to_service import service_client
from src.clients.clubs import ApiError, ClubsClient, ResponseValidationError, TransportError
from src.common_config import ServiceToServiceSettings
from src.events.clubs_client import ClubInfo, get_clubs, list_all_clubs, list_owned_clubs
from src.events.schemas import OwnedClub
from tests.events.conftest import CLUB_ID, CLUB_ID_2, CLUB_SLUG, CLUB_TITLE, club_payload

API_URL = "https://api.innohassle.ru/clubs/v0"


@pytest_asyncio.fixture
async def adapter(caller_accounts) -> AsyncIterator[ClubsClient]:
    async with service_client(
        caller_accounts, ServiceToServiceSettings(api_url=f"{API_URL}/"), "clubs", ClubsClient
    ) as client:
        yield client


@pytest.mark.asyncio
async def test_adapter_reads_current_process_credential_without_identity_headers(
    adapter, respx_mock, caller_accounts, make_service_token
):
    route = respx_mock.get(f"{API_URL}/s2s/clubs/").respond(200, json=[])
    for sub in ("initial", "reloaded"):
        token = make_service_token("clubs/s2s users", sub=sub)
        caller_accounts.api_key = SecretStr(token)
        assert await list_all_clubs(adapter) == []
        request = route.calls.last.request
        assert request.headers["Authorization"] == f"Bearer {token}"
        assert "X-Innohassle-User-Id" not in request.headers
        assert "X-Telegram-User-Id" not in request.headers
    assert route.call_count == 2


@pytest.mark.asyncio
async def test_list_owned_clubs_preserves_local_dto(
    caller_accounts, adapter: ClubsClient, respx_mock: respx.MockRouter
):
    route = respx_mock.get(f"{API_URL}/s2s/clubs/owned-by/leader").respond(
        200, json=[{"club_id": CLUB_ID, "title": CLUB_TITLE}]
    )

    clubs = await list_owned_clubs(adapter, "leader")

    assert clubs == [OwnedClub(club_id=CLUB_ID, title=CLUB_TITLE)]
    assert route.calls.last.request.headers["Authorization"] == f"Bearer {caller_accounts.api_key_value()}"


@pytest.mark.asyncio
async def test_list_all_clubs_maps_complete_callee_response(
    caller_accounts, adapter: ClubsClient, respx_mock: respx.MockRouter
):
    route = respx_mock.get(f"{API_URL}/s2s/clubs/").respond(200, json=[club_payload()])

    clubs = await list_all_clubs(adapter)

    assert clubs == [OwnedClub(club_id=CLUB_ID, title=CLUB_TITLE)]
    assert route.calls.last.request.headers["Authorization"] == f"Bearer {caller_accounts.api_key_value()}"


@pytest.mark.asyncio
async def test_get_clubs_omits_only_missing_clubs(caller_accounts, adapter: ClubsClient, respx_mock: respx.MockRouter):
    route = respx_mock.get(f"{API_URL}/s2s/clubs/by-id/{CLUB_ID}").respond(200, json=club_payload())
    respx_mock.get(f"{API_URL}/s2s/clubs/by-id/{CLUB_ID_2}").respond(404, json={"detail": "Club not found"})

    clubs = await get_clubs(adapter, {CLUB_ID, CLUB_ID_2})

    assert clubs == {CLUB_ID: ClubInfo(id=CLUB_ID, title=CLUB_TITLE, slug=CLUB_SLUG)}
    assert route.calls.last.request.headers["Authorization"] == f"Bearer {caller_accounts.api_key_value()}"


@pytest.mark.asyncio
async def test_get_clubs_empty_ids_do_not_request(adapter: ClubsClient, respx_mock: respx.MockRouter):
    assert await get_clubs(adapter, set()) == {}
    assert not respx_mock.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 500, 503])
async def test_get_clubs_propagates_other_api_failures(adapter: ClubsClient, respx_mock: respx.MockRouter, status: int):
    respx_mock.get(f"{API_URL}/s2s/clubs/by-id/{CLUB_ID}").respond(status, json={"detail": "Unavailable"})

    with pytest.raises(ApiError) as error:
        await get_clubs(adapter, {CLUB_ID})

    assert error.value.status_code == status


@pytest.mark.asyncio
async def test_get_clubs_rejects_incomplete_callee_payload(adapter: ClubsClient, respx_mock: respx.MockRouter):
    respx_mock.get(f"{API_URL}/s2s/clubs/by-id/{CLUB_ID}").respond(
        200, json={"id": CLUB_ID, "slug": CLUB_SLUG, "title": CLUB_TITLE}
    )

    with pytest.raises(ResponseValidationError):
        await get_clubs(adapter, {CLUB_ID})


@pytest.mark.asyncio
async def test_get_clubs_propagates_transport_failure(adapter: ClubsClient, respx_mock: respx.MockRouter):
    respx_mock.get(f"{API_URL}/s2s/clubs/by-id/{CLUB_ID}").mock(side_effect=httpx.ConnectError("Unavailable"))

    with pytest.raises(TransportError):
        await get_clubs(adapter, {CLUB_ID})


@pytest.mark.asyncio
async def test_service_client_closes_its_http_pool(caller_accounts):
    def capture(http: httpx.AsyncClient, url: str) -> httpx.AsyncClient:
        assert url == API_URL
        return http

    async with service_client(caller_accounts, ServiceToServiceSettings(api_url=API_URL), "clubs", capture) as http:
        assert not http.is_closed
    assert http.is_closed
