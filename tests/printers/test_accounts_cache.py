import asyncio
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from src.inh_accounts_sdk import inh_accounts
from tests.conftest_runtime_settings import PRINTERS_BOT_TOKEN


def test_auth_dependency_caches_3070_requests_for_45_telegram_ids(
    printers_client: TestClient,
    inh_accounts_mock_users: dict[str, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
):
    now = [0.0]
    monkeypatch.setattr(inh_accounts, "_user_cache_time", lambda: now[0])
    first_telegram_id = int(uuid4().hex[:12], 16)
    telegram_ids = [first_telegram_id + index for index in range(45)]
    user_urls = {
        f"{inh_accounts.api_url.rstrip('/')}/users/by-telegram-id/{telegram_id}" for telegram_id in telegram_ids
    }
    for telegram_id in telegram_ids:
        user_id = f"cache-user-{telegram_id}"
        monkeypatch.setitem(
            inh_accounts_mock_users,
            user_id,
            {
                "id": user_id,
                "innopolis_info": {
                    "email": f"{user_id}@innopolis.university",
                    "updated_at": "2026-01-01T00:00:00+00:00",
                },
                "telegram_info": {
                    "id": telegram_id,
                    "first_name": "Test",
                    "updated_at": "2026-01-01T00:00:00+00:00",
                },
            },
        )

    async def scenario() -> None:
        upstream_requests = []

        async def record_accounts_request(request: httpx.Request) -> None:
            if str(request.url) in user_urls:
                upstream_requests.append(request)

        # Observe real SDK dispatches to the shared external Accounts mock, without replacing SDK/auth logic.
        hooks = inh_accounts.get_authorized_client().event_hooks["request"]
        hooks.append(record_accounts_request)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=printers_client.app), base_url="http://printers.test"
            ) as api:

                async def request_user(telegram_id: int) -> None:
                    response = await api.get(
                        "/users/my_id", headers={"Authorization": f"Bearer {telegram_id}:{PRINTERS_BOT_TOKEN}"}
                    )
                    assert response.status_code == 200
                    assert response.json() == f"cache-user-{telegram_id}"

                await asyncio.gather(*(request_user(telegram_ids[index % 45]) for index in range(3070)))
                assert len(upstream_requests) == 45
                now[0] = 299.0
                await asyncio.gather(*(request_user(telegram_id) for telegram_id in telegram_ids))
                assert len(upstream_requests) == 45
                now[0] = 300.0
                await asyncio.gather(*(request_user(telegram_id) for telegram_id in telegram_ids))
                assert len(upstream_requests) == 90
        finally:
            hooks.remove(record_accounts_request)

    assert printers_client.portal is not None
    printers_client.portal.call(scenario)
