"""One Accounts client per application lifespan."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, FastAPI, Request

from src.common_config import ServiceSettingsBase
from src.logging_ import logger

if TYPE_CHECKING:
    from src.inh_accounts_sdk import InNoHassleAccounts


async def request_accounts(request: Request) -> InNoHassleAccounts:
    return request.app.state.inh_accounts


AccountsDep = Annotated["InNoHassleAccounts", Depends(request_accounts)]


@asynccontextmanager
async def accounts_lifespan(
    app: FastAPI | None, service: str, settings: ServiceSettingsBase
) -> AsyncGenerator[InNoHassleAccounts]:
    from src.auth.openapi import validate_routes
    from src.config_root_schema import load_root_settings
    from src.inh_accounts_sdk import InNoHassleAccounts

    if app is not None:
        validate_routes(app, service)
    root = load_root_settings()
    client = InNoHassleAccounts(
        service_name=service,
        environment=root.environment,
        api_url=settings.accounts.resolve_api_url("accounts", root.environment),
        api_key=settings.accounts.api_key,
        local_signing_key=root.local_signing_key,
        logger=logger,
    )
    try:
        await client.update_key_set()
        if app is not None:
            app.state.inh_accounts = client
        yield client
    finally:
        if app is not None and getattr(app.state, "inh_accounts", None) is client:
            del app.state.inh_accounts
        await client.aclose()
