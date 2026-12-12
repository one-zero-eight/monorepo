"""One Accounts client per application lifespan."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from logging import Logger
from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, FastAPI, Request
from pydantic import SecretStr

from src.common_config import DEFAULT_ACCOUNTS_API_URL
from src.logging_ import logger as default_logger

if TYPE_CHECKING:
    from src.inh_accounts_sdk import InNoHassleAccounts


async def request_accounts(request: Request) -> InNoHassleAccounts:
    return request.app.state.inh_accounts


AccountsDep = Annotated["InNoHassleAccounts", Depends(request_accounts)]


@asynccontextmanager
async def accounts_client(
    *,
    service_name: str,
    environment: str,
    api_url: str = DEFAULT_ACCOUNTS_API_URL,
    api_key: str | SecretStr | None = None,
    local_signing_key: str | SecretStr | None = None,
    logger: Logger = default_logger,
) -> AsyncGenerator[InNoHassleAccounts]:
    from src.inh_accounts_sdk import InNoHassleAccounts

    client = InNoHassleAccounts(
        service_name=service_name,
        environment=environment,
        api_url=api_url,
        api_key=api_key,
        local_signing_key=local_signing_key,
        logger=logger,
    )
    try:
        yield client
    finally:
        await client.aclose()


@asynccontextmanager
async def accounts_lifespan(
    app: FastAPI,
    *,
    service_name: str,
    environment: str,
    api_url: str = DEFAULT_ACCOUNTS_API_URL,
    api_key: str | SecretStr | None = None,
    local_signing_key: str | SecretStr | None = None,
    logger: Logger = default_logger,
) -> AsyncGenerator[InNoHassleAccounts]:
    from src.auth.openapi import validate_routes

    validate_routes(app, service_name)
    async with accounts_client(
        service_name=service_name,
        environment=environment,
        api_url=api_url,
        api_key=api_key,
        local_signing_key=local_signing_key,
        logger=logger,
    ) as client:
        await client.update_key_set()
        app.state.inh_accounts = client
        try:
            yield client
        finally:
            del app.state.inh_accounts
