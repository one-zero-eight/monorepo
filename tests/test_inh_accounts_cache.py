import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import httpx
import pytest
import pytest_asyncio
import respx
from pydantic import ValidationError

from src import dependencies
from src.inh_accounts_sdk import InNoHassleAccounts, UserTokenData

API_URL = "https://accounts-cache.test"
_TEST_API_JWT = "test-only-token"


def user_payload(user_id: str = "u-1", *, admin: bool = False) -> dict[str, Any]:
    return {
        "id": user_id,
        "innopolis_info": {
            "email": f"{user_id}@innopolis.university",
            "name": "Test user",
            "updated_at": "2026-01-01T00:00:00+00:00",
        },
        "telegram_info": {"id": 1001, "first_name": "Test", "updated_at": "2026-01-01T00:00:00+00:00"},
        "innohassle_admin": admin,
    }


@pytest_asyncio.fixture
async def accounts() -> AsyncGenerator[InNoHassleAccounts]:
    sdk = InNoHassleAccounts(api_url=API_URL, api_jwt_token=_TEST_API_JWT)
    try:
        yield sdk
    finally:
        await sdk.aclose()


@pytest.fixture
def clock(accounts: InNoHassleAccounts, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [0.0]
    monkeypatch.setattr(accounts, "_user_cache_time", lambda: now[0])
    return now


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lookup", "path"),
    [
        ({"innohassle_id": "u-1"}, "/users/by-id/u-1"),
        ({"email": "u-1@innopolis.university"}, "/users/by-innomail/u-1@innopolis.university"),
        ({"telegram_id": 1001}, "/users/by-telegram-id/1001"),
    ],
)
async def test_successful_lookups_expire_after_300_seconds_without_sliding_ttl(accounts, clock, lookup, path):
    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(f"{API_URL}{path}").respond(200, json=user_payload())
        first = await accounts.get_user(**lookup)
        assert first is not None and not first.innohassle_admin
        route.respond(200, json=user_payload(admin=True))
        clock[0] = 299.0
        cached = await accounts.get_user(**lookup)
        assert cached is not None and not cached.innohassle_admin
        assert route.call_count == 1
        clock[0] = 300.0
        refreshed = await accounts.get_user(**lookup)
        assert refreshed is not None and refreshed.innohassle_admin
        assert route.call_count == 2


@pytest.mark.asyncio
async def test_callers_cannot_mutate_cached_profiles(accounts, clock):
    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(f"{API_URL}/users/by-id/u-1").respond(200, json=user_payload())
        first = await accounts.get_user(innohassle_id="u-1")
        assert first is not None and first.telegram_info is not None
        first.innohassle_admin = True
        first.innopolis_info.email = "changed@innopolis.university"
        first.telegram_info.id = 9999
        second = await accounts.get_user(innohassle_id="u-1")
        assert second is not None and second.telegram_info is not None
        assert not second.innohassle_admin
        assert second.innopolis_info.email == "u-1@innopolis.university"
        assert second.telegram_info.id == 1001
        assert second is not first
        assert route.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["not-found", "server-error", "connection-error", "invalid-response"])
async def test_unsuccessful_lookups_are_not_cached(accounts, clock, outcome):
    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(f"{API_URL}/users/by-id/u-1")
        if outcome == "not-found":
            route.respond(404)
            assert await accounts.get_user(innohassle_id="u-1") is None
        elif outcome == "server-error":
            route.respond(503)
            with pytest.raises(httpx.HTTPStatusError):
                await accounts.get_user(innohassle_id="u-1")
        elif outcome == "connection-error":
            route.mock(side_effect=httpx.ConnectError("Accounts unavailable"))
            with pytest.raises(httpx.ConnectError):
                await accounts.get_user(innohassle_id="u-1")
        else:
            route.respond(200, json={"id": "u-1"})
            with pytest.raises(ValidationError):
                await accounts.get_user(innohassle_id="u-1")
        route.respond(200, json=user_payload())
        user = await accounts.get_user(innohassle_id="u-1")
        assert user is not None and user.id == "u-1"
        assert await accounts.get_user(innohassle_id="u-1") == user
        assert route.call_count == 2


@pytest.mark.asyncio
async def test_expired_data_is_not_served_when_accounts_fails(accounts, clock):
    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(f"{API_URL}/users/by-id/u-1").respond(200, json=user_payload(admin=True))
        assert await accounts.get_user(innohassle_id="u-1") is not None
        clock[0] = 300.0
        route.respond(503)
        with pytest.raises(httpx.HTTPStatusError):
            await accounts.get_user(innohassle_id="u-1")
        route.respond(404)
        assert await accounts.get_user(innohassle_id="u-1") is None
        assert route.call_count == 3


@pytest.mark.asyncio
async def test_lookup_priority_is_preserved_when_secondary_identifier_is_cached(accounts, clock):
    with respx.mock(assert_all_called=True) as boundary:
        email = boundary.get(f"{API_URL}/users/by-innomail/u-2@innopolis.university").respond(
            200, json=user_payload("u-2")
        )
        missing = boundary.get(f"{API_URL}/users/by-id/missing").respond(404)
        primary = boundary.get(f"{API_URL}/users/by-id/u-1").respond(200, json=user_payload("u-1"))
        secondary = await accounts.get_user(email="u-2@innopolis.university")
        assert secondary is not None and secondary.id == "u-2"
        for _ in range(2):
            user = await accounts.get_user(innohassle_id="missing", email="u-2@innopolis.university")
            assert user is not None and user.id == "u-2"
        user = await accounts.get_user(innohassle_id="u-1", email="u-2@innopolis.university")
        assert user is not None and user.id == "u-1"
        assert email.call_count == 1
        assert missing.call_count == 2
        assert primary.call_count == 1


@pytest.mark.asyncio
async def test_parallel_lookups_share_one_request_and_return_independent_models(accounts, clock):
    started, release = asyncio.Event(), asyncio.Event()

    async def fetch(request: httpx.Request) -> httpx.Response:
        started.set()
        await release.wait()
        return httpx.Response(200, json=user_payload())

    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(f"{API_URL}/users/by-telegram-id/1001").mock(side_effect=fetch)
        callers = [asyncio.create_task(accounts.get_user(telegram_id=1001)) for _ in range(64)]
        await started.wait()
        release.set()
        users = await asyncio.gather(*callers)
        assert all(user is not None and user.id == "u-1" for user in users)
        assert len({id(user) for user in users}) == 64
        assert route.call_count == 1


@pytest.mark.asyncio
async def test_cancelling_one_waiter_does_not_cancel_other_waiters(accounts, clock):
    started, release = asyncio.Event(), asyncio.Event()

    async def fetch(request: httpx.Request) -> httpx.Response:
        started.set()
        await release.wait()
        return httpx.Response(200, json=user_payload())

    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(f"{API_URL}/users/by-id/u-1").mock(side_effect=fetch)
        cancelled = asyncio.create_task(accounts.get_user(innohassle_id="u-1"))
        await started.wait()
        survivor = asyncio.create_task(accounts.get_user(innohassle_id="u-1"))
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        release.set()
        user = await survivor
        assert user is not None and user.id == "u-1"
        assert route.call_count == 1


@pytest.mark.asyncio
async def test_failed_shared_request_can_be_retried(accounts, clock):
    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(f"{API_URL}/users/by-id/u-1").respond(503)
        results = await asyncio.gather(
            *(accounts.get_user(innohassle_id="u-1") for _ in range(32)), return_exceptions=True
        )
        assert all(isinstance(result, httpx.HTTPStatusError) for result in results)
        assert route.call_count == 1
        route.respond(200, json=user_payload())
        assert await accounts.get_user(innohassle_id="u-1") is not None
        assert route.call_count == 2


@pytest.mark.asyncio
async def test_close_clears_cached_data(accounts, clock):
    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(f"{API_URL}/users/by-id/u-1").respond(200, json=user_payload())
        assert await accounts.get_user(innohassle_id="u-1") is not None
        await accounts.aclose()
        route.respond(200, json=user_payload(admin=True))
        user = await accounts.get_user(innohassle_id="u-1")
        assert user is not None and user.innohassle_admin
        assert route.call_count == 2


@pytest.mark.asyncio
async def test_close_cancels_pending_http_requests(accounts, clock):
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def fetch(request: httpx.Request) -> httpx.Response:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return httpx.Response(200, json=user_payload())

    with respx.mock(assert_all_called=False) as boundary:
        boundary.get(f"{API_URL}/users/by-id/u-1").mock(side_effect=fetch)
        waiter = asyncio.create_task(accounts.get_user(innohassle_id="u-1"))
        await started.wait()
        await accounts.aclose()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert cancelled.is_set()
        assert not accounts._pending_user_requests
        assert accounts._http is None


@pytest.mark.asyncio
async def test_cache_is_bounded_and_evicts_least_recently_used_lookups(accounts, clock):
    def fetch(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=user_payload(request.url.path.rsplit("/", 1)[-1]))

    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(url__startswith=f"{API_URL}/users/by-id/").mock(side_effect=fetch)
        for index in range(1024):
            await accounts.get_user(innohassle_id=str(index))
        await accounts.get_user(innohassle_id="0")
        await accounts.get_user(innohassle_id="1024")
        await accounts.get_user(innohassle_id="0")
        assert route.call_count == 1025
        await accounts.get_user(innohassle_id="1")
        assert route.call_count == 1026
        assert len(accounts._user_cache) == 1024


@pytest.mark.asyncio
async def test_3070_calls_for_45_telegram_ids_are_coalesced_within_ttl(accounts, clock):
    def fetch(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=user_payload(request.url.path.rsplit("/", 1)[-1]))

    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(url__startswith=f"{API_URL}/users/by-telegram-id/").mock(side_effect=fetch)
        users = await asyncio.gather(*(accounts.get_user(telegram_id=1000 + index % 45) for index in range(3070)))
        assert all(user is not None for user in users)
        assert len({user.id for user in users if user is not None}) == 45
        assert route.call_count == 45
        clock[0] = 300.0
        await asyncio.gather(*(accounts.get_user(telegram_id=1000 + index) for index in range(45)))
        assert route.call_count == 90


@pytest.mark.asyncio
@pytest.mark.parametrize("initially_admin", [False, True])
async def test_permission_checks_always_use_cached_roles_until_ttl(accounts, clock, initially_admin, monkeypatch):
    monkeypatch.setattr(dependencies, "inh_accounts", accounts)
    auth = UserTokenData(innohassle_id="u-1", email="u-1@innopolis.university")

    async def assert_access(allowed: bool) -> None:
        if allowed:
            assert await dependencies.ensure_innohassle_admin(auth) == auth
        else:
            with pytest.raises(dependencies.NotAdminException):
                await dependencies.ensure_innohassle_admin(auth)

    with respx.mock(assert_all_called=True) as boundary:
        route = boundary.get(f"{API_URL}/users/by-id/u-1").respond(200, json=user_payload(admin=initially_admin))
        await assert_access(initially_admin)
        route.respond(200, json=user_payload(admin=not initially_admin))
        clock[0] = 299.0
        await assert_access(initially_admin)
        assert route.call_count == 1
        clock[0] = 300.0
        await assert_access(not initially_admin)
        assert route.call_count == 2
