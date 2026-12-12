import asyncio

import httpx

from src.accounts_runtime import get_accounts


def test_concurrent_bot_requests_use_signed_actor_without_accounts_lookups(printers_client, make_service_token):
    actors = [f"{index:024x}" for index in range(1, 46)]
    tokens = {actor: make_service_token("printers/bot", actor=actor) for actor in actors}
    requests = []

    async def record(request):
        requests.append(request.url)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=printers_client.app), base_url="http://printers.test"
        ) as api:

            async def request_user(actor):
                result = await api.get("/users/my_id", headers={"Authorization": "Bearer " + tokens[actor]})
                assert result.status_code == 200
                assert result.json() == actor

            await asyncio.gather(*(request_user(actor) for actor in actors))

    hooks = get_accounts("printers").get_authorized_client().event_hooks["request"]
    hooks.append(record)
    try:
        asyncio.run(scenario())
    finally:
        hooks.remove(record)
    assert not requests
