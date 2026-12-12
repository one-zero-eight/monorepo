from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext

import httpx

from src.auth.claims import ServiceClaims, UserClaims
from src.auth.scopes import ACCOUNTS_ID_HEADER, TELEGRAM_ID_HEADER
from src.common_config import DEFAULT_GATEWAY, OptionalServiceToServiceSettings, ServiceToServiceSettings
from src.inh_accounts_sdk import OFFICIAL_ACCOUNTS_HOSTS, InNoHassleAccounts


class ServiceToServiceAuth(httpx.Auth):
    """Authenticate calls to one service via the gateway or directly in development."""

    def __init__(self, accounts: InNoHassleAccounts, target: ServiceToServiceSettings, *, audience: str):
        self.accounts = accounts
        self.target = target
        self.audience = audience
        self.api_url = target.api_url or f"{DEFAULT_GATEWAY}/{audience}/v0"
        self.origin = httpx.URL(self.api_url)
        if not self.origin.host or self.origin.scheme not in ("http", "https"):
            raise ValueError(f"{audience} integration requires an absolute HTTP(S) URL")
        self.uses_gateway = self.origin.host in OFFICIAL_ACCOUNTS_HOSTS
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
            local = self.target.local_token
            token = local.get_secret_value() if local else await self.accounts.dev_internal_token(self.audience)
            uid = request.headers.pop(ACCOUNTS_ID_HEADER, None)
            telegram = request.headers.pop(TELEGRAM_ID_HEADER, None)
            if uid is not None and telegram is not None:
                raise ValueError("Provide at most one actor header")
            if uid is not None or telegram is not None:
                # Direct calls bypass the gateway. Never silently substitute the local key owner.
                claims = await self.accounts.verify(token, audience=self.audience)
                user = claims.actor if isinstance(claims, ServiceClaims) else claims
                if (
                    not isinstance(user, UserClaims)
                    or (uid is not None and uid != user.uid)
                    or (telegram is not None and (user.telegram_id is None or telegram != str(user.telegram_id)))
                ):
                    raise ValueError("Local token does not match the requested actor")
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
    if not accounts.api_key_value() and (auth.uses_gateway or not integration.local_token):
        required = "accounts.api_key" if auth.uses_gateway else "accounts.api_key or local_token"
        raise ValueError(f"{audience} integration requires {required}")
    async with httpx.AsyncClient(auth=auth, transport=transport) as http:
        yield factory(http, auth.api_url)


def optional_service_client[T](
    accounts: InNoHassleAccounts,
    integration: OptionalServiceToServiceSettings,
    audience: str,
    factory: Callable[[httpx.AsyncClient, str], T],
) -> AbstractAsyncContextManager[T | None]:
    if not integration.enabled:
        return nullcontext()
    return service_client(accounts, integration, audience, factory)
