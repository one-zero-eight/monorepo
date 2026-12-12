"""Per-service Accounts clients, created at startup rather than when importing the SDK."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from src.auth.openapi import validate_routes
from src.common_config import ServiceSettingsBase
from src.inh_accounts_sdk import InNoHassleAccounts
from src.logging_ import logger

_clients: dict[str, InNoHassleAccounts] = {}


def get_accounts(service: str) -> InNoHassleAccounts:
    if service not in _clients:
        raise RuntimeError(f"Accounts client for {service} has not been started")
    return _clients[service]


def request_accounts(request: Request) -> InNoHassleAccounts:
    return request.app.state.inh_accounts


async def start_accounts(app: FastAPI | None, service: str, settings: ServiceSettingsBase) -> InNoHassleAccounts:
    from src.config_root_schema import load_root_settings

    if app is not None:
        validate_routes(app, service)
    root = load_root_settings()
    client = InNoHassleAccounts(
        service_name=service,
        environment=root.environment,
        api_url=settings.accounts.api_url,
        api_key=settings.accounts.api_key,
        local_signing_key=root.local_signing_key,
        logger=logger,
    )
    try:
        await client.update_key_set()
    except BaseException:
        await client.aclose()
        raise
    _clients[service] = client
    if app is not None:
        app.state.inh_accounts = client
    return client


@asynccontextmanager
async def accounts_lifespan(
    app: FastAPI | None, service: str, settings: ServiceSettingsBase
) -> AsyncGenerator[InNoHassleAccounts]:
    client = await start_accounts(app, service, settings)
    try:
        yield client
    finally:
        if _clients.get(service) is client:
            _clients.pop(service)
        if app is not None and getattr(app.state, "inh_accounts", None) is client:
            del app.state.inh_accounts
        await client.aclose()


async def close_accounts(service: str) -> None:
    client = _clients.pop(service, None)
    if client is not None:
        await client.aclose()
