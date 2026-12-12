from collections.abc import AsyncGenerator

import httpx

from src.auth.scopes import ACCOUNTS_ID_HEADER, TELEGRAM_ID_HEADER
from src.common_config import NeighborSettings
from src.inh_accounts_sdk import InNoHassleAccounts


class NeighborAuth(httpx.Auth):
    def __init__(self, accounts: InNoHassleAccounts, neighbor: NeighborSettings, aud: str):
        self.accounts = accounts
        self.neighbor = neighbor
        self.aud = aud
        self.origin = httpx.URL(neighbor.api_url)
        self.gateway = self.origin.host in {"api.innohassle.ru", "p.inh.tatar", "gateway"}
        if accounts.environment == "production" and not self.gateway:
            raise ValueError("Production neighbors must be reached through the gateway")

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        if (request.url.scheme, request.url.netloc) != (self.origin.scheme, self.origin.netloc):
            raise ValueError("Neighbor credentials cannot be sent to a different origin")
        if self.gateway:
            token = self.accounts.api_key_value()
            if not token:
                raise ValueError("Accounts API key is required for gateway calls")
        else:
            request.headers.pop(ACCOUNTS_ID_HEADER, None)
            request.headers.pop(TELEGRAM_ID_HEADER, None)
            local = self.neighbor.local_token
            token = local.get_secret_value() if local else await self.accounts.dev_internal_token(self.aud)
        request.headers["Authorization"] = f"Bearer {token}"
        yield request
