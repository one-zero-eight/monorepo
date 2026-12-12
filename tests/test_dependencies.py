"""Common user/admin dependencies reject wrong kinds and never fetch roles for internal JWTs."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from src.auth import AdminDep, PublicDep, UserDep
from src.inh_accounts_sdk import InNoHassleAccounts


@pytest.mark.asyncio
async def test_user_admin_optional_contracts(make_internal_token, internal_signing_key):
    accounts = InNoHassleAccounts(service_name="clubs", environment="testing")
    accounts.key_set = {"keys": [internal_signing_key.as_dict(private=False)]}
    app = FastAPI()
    app.state.inh_accounts = accounts

    @app.get("/user")
    async def user(auth: UserDep):
        return auth.user.uid

    @app.get("/admin")
    async def admin(auth: AdminDep):
        return auth.user.uid

    @app.get("/optional")
    async def optional(auth: PublicDep):
        return auth.user.uid if auth else None

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/optional")).json() is None
        assert (await client.get("/user")).status_code == 401
        for token, status in [("invalid", 401), (make_internal_token("clubs", scope="clubs/s2s", act_sub="all"), 403)]:
            assert (await client.get("/user", headers={"Authorization": "Bearer " + token})).status_code == status
        token = make_internal_token("clubs", uid="507f1f77bcf86cd799439011", roles=["innohassle_admin"])
        headers = {"Authorization": "Bearer " + token}
        assert (await client.get("/user", headers=headers)).status_code == 200
        assert (await client.get("/admin", headers=headers)).status_code == 200
        assert (
            await client.get("/user", headers={**headers, "X-Innohassle-User-Id": "507f1f77bcf86cd799439012"})
        ).json() == "507f1f77bcf86cd799439011"
        token = make_internal_token("clubs", uid="507f1f77bcf86cd799439011")
        assert (await client.get("/admin", headers={"Authorization": "Bearer " + token})).status_code == 403
    await accounts.aclose()
