"""HTTP-only gateway boundary for real sender/receiver contracts (not an auth dependency override)."""

import httpx


def gateway_transport(
    app, audience: str, keys: dict[str, str], users: dict, make_internal_token
) -> httpx.MockTransport:
    async def forward(request: httpx.Request) -> httpx.Response:
        key = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if key not in keys:
            return httpx.Response(401)
        scopes = [scope for scope in keys[key].split() if scope.startswith(audience + "/")]
        if not scopes:
            return httpx.Response(403)
        uid = request.headers.get("X-Innohassle-User-Id")
        telegram = request.headers.get("X-Telegram-User-Id")
        if uid and telegram:
            return httpx.Response(403)
        if telegram and f"{audience}/bot" not in scopes:
            return httpx.Response(403)
        account = (
            (
                users.get(uid)
                if uid
                else next(
                    (user for user in users.values() if str((user.get("telegram_info") or {}).get("id")) == telegram),
                    None,
                )
            )
            if uid or telegram
            else None
        )
        if (uid or telegram) and account is None:
            return httpx.Response(403)
        actor = {}
        if account is not None:
            scopes = [scope for scope in scopes if scope.endswith(("/bot", "/ai-tools", "/book-for-user"))]
            if not scopes:
                return httpx.Response(403)
            info, linked = account.get("innopolis_info") or {}, account.get("telegram_info") or {}
            actor = {
                "email": info.get("email", ""),
                "name": info.get("name"),
                "telegram_id": linked.get("id"),
                "telegram_username": linked.get("username"),
                "roles": [
                    role
                    for role, enabled in (
                        ("innohassle_admin", account.get("innohassle_admin")),
                        ("staff", info.get("is_staff")),
                        ("student", info.get("is_student")),
                    )
                    if enabled
                ],
            }
        token = make_internal_token(
            audience, scope=" ".join(scopes), act_sub=account["id"] if account else "all", **actor
        )
        headers = {
            name: value
            for name, value in request.headers.items()
            if name not in {"host", "authorization", "cookie", "x-innohassle-user-id", "x-telegram-user-id"}
        }
        headers["Authorization"] = "Bearer " + token
        path = request.url.raw_path.decode().removeprefix(f"/{audience}/v0")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://receiver") as client:
            response = await client.request(request.method, path, headers=headers, content=await request.aread())
        return httpx.Response(
            response.status_code,
            content=response.content,
            headers={
                name: value
                for name, value in response.headers.items()
                if name not in {"content-encoding", "content-length", "transfer-encoding"}
            },
        )

    return httpx.MockTransport(forward)
