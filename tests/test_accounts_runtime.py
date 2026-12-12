"""Actual SDK/HTTP-client lifecycle; only the external Accounts boundary is simulated."""

import asyncio

import httpx
import pytest
import respx
from fastapi import FastAPI

from src.accounts_runtime import accounts_lifespan, get_accounts, start_accounts
from src.common_config import AccountsSettings, ServiceSettingsBase

API_URL = "https://runtime-accounts.test/accounts/v0"


@pytest.fixture
def runtime_settings():
    return ServiceSettingsBase(accounts=AccountsSettings(api_url=API_URL))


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
async def test_failed_or_cancelled_key_loading_closes_http_and_never_registers(
    runtime_settings, http_clients, cancelled
):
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
            await start_accounts(app, "failed-runtime", runtime_settings)
    assert len(http_clients) == 1 and http_clients[0].is_closed
    assert not hasattr(app.state, "inh_accounts")
    with pytest.raises(RuntimeError, match="not been started"):
        get_accounts("failed-runtime")


@pytest.mark.asyncio
async def test_ownership_closes_on_later_startup_failure_and_keeps_other_service_alive(
    runtime_settings, http_clients, internal_signing_key
):
    first, second = FastAPI(), FastAPI()
    with respx.mock(assert_all_mocked=True) as boundary:
        boundary.get(API_URL + "/.well-known/dev-jwks.json").respond(
            200, json={"keys": [internal_signing_key.as_dict(private=False)]}
        )
        async with accounts_lifespan(first, "first-runtime", runtime_settings) as first_client:
            assert first.state.inh_accounts is get_accounts("first-runtime") is first_client

            async def fail_during_startup():
                async with accounts_lifespan(second, "second-runtime", runtime_settings) as second_client:
                    assert second.state.inh_accounts is second_client and second_client is not first_client
                    raise RuntimeError("later resource failed")

            with pytest.raises(RuntimeError, match="later resource failed"):
                await fail_during_startup()
            assert http_clients[1].is_closed and not http_clients[0].is_closed
            assert not hasattr(second.state, "inh_accounts")
            assert get_accounts("first-runtime") is first_client
            with pytest.raises(RuntimeError, match="not been started"):
                get_accounts("second-runtime")
    assert all(client.is_closed for client in http_clients)
    assert not hasattr(first.state, "inh_accounts")
