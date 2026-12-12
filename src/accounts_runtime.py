"""One Accounts client per application lifespan."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, FastAPI, Request

from src.common_config import DEFAULT_GATEWAY, AccountsSettings
from src.logging_ import logger

if TYPE_CHECKING:
    from src.config_root_schema import Settings
    from src.inh_accounts_sdk import InNoHassleAccounts


async def request_accounts(request: Request) -> InNoHassleAccounts:
    return request.app.state.inh_accounts


AccountsDep = Annotated["InNoHassleAccounts", Depends(request_accounts)]


@asynccontextmanager
async def accounts_client(
    service: str, accounts: AccountsSettings, root: Settings
) -> AsyncGenerator[InNoHassleAccounts]:
    from src.inh_accounts_sdk import InNoHassleAccounts

    client = InNoHassleAccounts(
        service_name=service,
        environment=root.environment,
        api_url=accounts.api_url or f"{DEFAULT_GATEWAY}/accounts/v0",
        api_key=accounts.api_key,
        local_signing_key=root.local_signing_key,
        logger=logger,
    )
    try:
        yield client
    finally:
        await client.aclose()


@asynccontextmanager
async def accounts_lifespan(
    app: FastAPI, service: str, accounts: AccountsSettings, root: Settings
) -> AsyncGenerator[InNoHassleAccounts]:
    from src.auth.openapi import validate_routes

    validate_routes(app, service)
    async with accounts_client(service, accounts, root) as client:
        await client.update_key_set()
        app.state.inh_accounts = client
        try:
            yield client
        finally:
            del app.state.inh_accounts
