from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

import httpx

from src.auth.scopes import ACCOUNTS_ID_HEADER, TELEGRAM_ID_HEADER
from src.common_config import ServiceToServiceSettings
from src.inh_accounts_sdk import OFFICIAL_ACCOUNTS_HOSTS, InNoHassleAccounts


class ServiceToServiceAuth(httpx.Auth):
    """Authenticate calls to one service via the gateway or directly in development."""

    def __init__(self, accounts: InNoHassleAccounts, target: ServiceToServiceSettings, *, audience: str):
        self.accounts = accounts
        self.target = target
        self.audience = audience
        self.api_url = target.resolve_api_url(audience, accounts.environment)
        self.origin = httpx.URL(self.api_url)
        self.uses_gateway = self.origin.host in OFFICIAL_ACCOUNTS_HOSTS or self.origin.host == "gateway"
        if accounts.environment == "production" and not self.uses_gateway:
            raise ValueError("Service-to-service requests must use the gateway in production")

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        if (request.url.scheme, request.url.netloc) != (self.origin.scheme, self.origin.netloc):
            raise ValueError("Service credentials cannot be sent to a different origin")
        if self.uses_gateway:
            token = self.accounts.api_key_value()
            if not token:
                raise ValueError("Accounts API key is required for gateway calls")
        else:
            request.headers.pop(ACCOUNTS_ID_HEADER, None)
            request.headers.pop(TELEGRAM_ID_HEADER, None)
            local = self.target.local_token
            token = local.get_secret_value() if local else await self.accounts.dev_internal_token(self.audience)
        request.headers["Authorization"] = f"Bearer {token}"
        yield request


@asynccontextmanager
async def service_client[T](
    accounts: InNoHassleAccounts,
    integration: ServiceToServiceSettings,
    audience: str,
    factory: Callable[[httpx.AsyncClient, str], T],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncGenerator[T]:
    """Keep the HTTP connection pool open for the lifetime of the generated client."""
    auth = ServiceToServiceAuth(accounts, integration, audience=audience)
    async with httpx.AsyncClient(auth=auth, transport=transport) as http:
        yield factory(http, auth.api_url)
