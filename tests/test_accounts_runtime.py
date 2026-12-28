"""Actual SDK/HTTP-client lifecycle; only the external Accounts boundary is simulated."""

import asyncio
import logging

import httpx
import pytest
import respx
from fastapi import FastAPI

from src.accounts_runtime import AccountsDep, accounts_client, accounts_lifespan, request_accounts
from src.auth import UserDep
from src.common_config import Environment

API_URL = "https://runtime-accounts.test/accounts/v0"


@pytest.fixture
def http_clients(monkeypatch):
    original = httpx.AsyncClient
    clients = []

    def create(*args, **kwargs):
        client = original(*args, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", create)
    return clients


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_failed_or_cancelled_key_loading_closes_http_and_never_registers(http_clients, cancelled):
    app = FastAPI()
    # A cancelled request never completes RESPX's response/call record.
    with respx.mock(assert_all_mocked=True, assert_all_called=not cancelled) as boundary:
        route = boundary.get(API_URL + "/.well-known/dev-jwks.json")
        if cancelled:

            async def cancel_request(_request):
                raise asyncio.CancelledError

            route.mock(side_effect=cancel_request)
        else:
            route.respond(503)
        with pytest.raises(asyncio.CancelledError if cancelled else httpx.HTTPStatusError):
            async with accounts_lifespan(
                app, service_name="failed-runtime", environment=Environment.TESTING, api_url=API_URL
            ):
                pytest.fail("Lifespan started without verification keys")
    assert len(http_clients) == 1 and http_clients[0].is_closed
    assert not hasattr(app.state, "inh_accounts")


@pytest.mark.asyncio
async def test_lifespan_uses_default_accounts_url_and_explicit_credentials(mock_inh_accounts_http):
    logger = logging.getLogger(__name__)
    async with accounts_lifespan(
        FastAPI(), service_name="clubs", environment=Environment.PRODUCTION, api_key="test-key", logger=logger
    ) as client:
        assert client.service_name == "clubs"
        assert client.api_url == "https://api.innohassle.ru/accounts/v0"
        assert client.api_key_value() == "test-key"
        assert client.logger is logger
        assert mock_inh_accounts_http.calls.last.request.url == f"{client.api_url}/.well-known/internal-jwks.json"


@pytest.mark.asyncio
async def test_lifespans_isolate_two_apps_of_the_same_service(http_clients, internal_signing_key):
    first, second = FastAPI(), FastAPI()
    with respx.mock(assert_all_mocked=True) as boundary:
        boundary.get(API_URL + "/.well-known/dev-jwks.json").respond(
            200, json={"keys": [internal_signing_key.as_dict(private=False)]}
        )
        async with accounts_lifespan(
            first, service_name="clubs", environment=Environment.TESTING, api_url=API_URL
        ) as first_client:
            assert first.state.inh_accounts is first_client

            async def fail_during_startup():
                async with accounts_lifespan(
                    second, service_name="clubs", environment=Environment.TESTING, api_url=API_URL
                ) as second_client:
                    assert second.state.inh_accounts is second_client and second_client is not first_client
                    raise RuntimeError("later resource failed")

            with pytest.raises(RuntimeError, match="later resource failed"):
                await fail_during_startup()
            assert http_clients[1].is_closed and not http_clients[0].is_closed
            assert not hasattr(second.state, "inh_accounts")
            assert first.state.inh_accounts is first_client
    assert all(client.is_closed for client in http_clients)
    assert not hasattr(first.state, "inh_accounts")


@pytest.mark.asyncio
async def test_accounts_dependency_override_is_shared_by_auth_and_route(internal_signing_key, make_internal_token):
    from src.inh_accounts_sdk import InNoHassleAccounts

    app = FastAPI()
    sdk = InNoHassleAccounts(service_name="clubs", environment="testing")
    sdk.key_set = {"keys": [internal_signing_key.as_dict(private=False)]}
    calls = []

    async def override():
        calls.append(sdk)
        return sdk

    app.dependency_overrides[request_accounts] = override

    @app.get("/me")
    async def me(auth: UserDep, accounts: AccountsDep):
        assert accounts is sdk
        return auth.user.uid

    uid = "507f1f77bcf86cd799439011"
    token = make_internal_token("clubs", uid=uid)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/me", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200 and response.json() == uid
    assert calls == [sdk]
    await sdk.aclose()


@pytest.mark.asyncio
async def test_outgoing_bot_client_needs_no_verification_keys():
    with respx.mock(assert_all_mocked=True, assert_all_called=False):
        async with accounts_client(
            service_name="printers-bot", environment=Environment.TESTING, api_url=API_URL, api_key="test-key"
        ) as client:
            assert client.service_name == "printers-bot"
            assert client.api_url == API_URL
            assert client.environment == Environment.TESTING
            assert client.api_key_value() == "test-key"
