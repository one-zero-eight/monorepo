from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
import respx
from pydantic import SecretStr

from src.auth.service_to_service import service_client
from src.clients.clubs import ApiError, ClubsClient, ResponseValidationError, TransportError
from src.common_config import ServiceToServiceSettings
from src.events.clubs_client import list_all_clubs, list_owned_clubs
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
        assert await list_all_clubs(adapter) == {}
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
    route = respx_mock.get(f"{API_URL}/s2s/clubs/").respond(
        200, json=[club_payload(), club_payload(CLUB_ID_2, "second", "Second")]
    )
    clubs = await list_all_clubs(adapter)
    assert clubs[CLUB_ID].slug == CLUB_SLUG
    assert clubs[CLUB_ID_2].title == "Second"
    assert route.call_count == 1
    assert route.calls.last.request.headers["Authorization"] == f"Bearer {caller_accounts.api_key_value()}"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 500, 503])
async def test_list_all_clubs_propagates_other_api_failures(
    adapter: ClubsClient, respx_mock: respx.MockRouter, status: int
):
    respx_mock.get(f"{API_URL}/s2s/clubs/").respond(status, json={"detail": "Unavailable"})

    with pytest.raises(ApiError) as error:
        await list_all_clubs(adapter)

    assert error.value.status_code == status


@pytest.mark.asyncio
async def test_list_all_clubs_rejects_incomplete_callee_payload(adapter: ClubsClient, respx_mock: respx.MockRouter):
    respx_mock.get(f"{API_URL}/s2s/clubs/").respond(200, json=[{"id": CLUB_ID, "slug": CLUB_SLUG, "title": CLUB_TITLE}])

    with pytest.raises(ResponseValidationError):
        await list_all_clubs(adapter)


@pytest.mark.asyncio
async def test_list_all_clubs_propagates_transport_failure(adapter: ClubsClient, respx_mock: respx.MockRouter):
    respx_mock.get(f"{API_URL}/s2s/clubs/").mock(side_effect=httpx.ConnectError("Unavailable"))

    with pytest.raises(TransportError):
        await list_all_clubs(adapter)


@pytest.mark.asyncio
async def test_service_client_closes_its_http_pool(caller_accounts):
    def capture(http: httpx.AsyncClient, url: str) -> httpx.AsyncClient:
        assert url == API_URL
        return http

    async with service_client(caller_accounts, ServiceToServiceSettings(api_url=API_URL), "clubs", capture) as http:
        assert not http.is_closed
    assert http.is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [API_URL, "http://localhost:8014"])
async def test_missing_credential_fails_at_startup(caller_accounts, url):
    caller_accounts.api_key = None
    target = ServiceToServiceSettings(api_url=url)
    with pytest.raises(ValueError, match="clubs"):
        async with service_client(caller_accounts, target, "clubs", ClubsClient):
            pytest.fail("initialized an unusable client")


@pytest.mark.asyncio
async def test_direct_service_client_accepts_local_token_without_key(caller_accounts):
    caller_accounts.api_key = None
    target = ServiceToServiceSettings(api_url="http://localhost:8014", local_token=SecretStr("local-token"))

    def respond(request):
        assert request.headers["Authorization"] == "Bearer local-token"
        return httpx.Response(200, json=[])

    async with service_client(
        caller_accounts, target, "clubs", ClubsClient, transport=httpx.MockTransport(respond)
    ) as clubs:
        assert await list_all_clubs(clubs) == {}


@pytest.mark.asyncio
async def test_dev_token_exchange_failure_becomes_safe_502(caller_accounts, respx_mock, tmp_path, monkeypatch):
    import logging
    from pathlib import Path

    from fastapi import FastAPI

    from src.common_config import Environment
    from src.common_fastapi import tune_fastapi
    from src.config_root_schema import Settings

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    respx_mock.post(caller_accounts.api_url + "/dev/internal-token").respond(403, text="private diagnosis")
    app = FastAPI()
    tune_fastapi(app, Settings(environment=Environment.TESTING), logging.getLogger(__name__), "test")
    target = ServiceToServiceSettings(api_url="http://localhost:8014")
    async with service_client(caller_accounts, target, "clubs", ClubsClient) as clubs:

        @app.get("/clubs")
        async def list_clubs():
            return await list_all_clubs(clubs)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/clubs")
    assert response.status_code == 502
    assert response.json() == {"detail": "Clubs request failed"}
