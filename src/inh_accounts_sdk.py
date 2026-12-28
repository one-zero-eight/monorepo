"""Accounts API and internal token verification."""

import asyncio
import datetime as dtm
import hmac
import json
import logging
import tempfile
import time as tm
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlparse

import httpx
from cachetools import TTLCache
from joserfc import jws, jwt
from joserfc.errors import InvalidKeyIdError, JoseError
from joserfc.jwk import KeySet, KeySetSerialization, OKPKey
from joserfc.jwt import JWTClaimsRegistry
from pydantic import BaseModel, SecretStr

from src.auth.claims import Claims, UserClaims, parse_claims
from src.auth.errors import VerificationKeysUnavailableError
from src.auth.scopes import ADMIN_ROLE
from src.common_config import DEFAULT_ACCOUNTS_API_URL, Environment

_USER_CACHE_TTL_SECONDS = 300
_USER_CACHE_MAXSIZE = 1024
DEV_JWKS_PATH = Path(__file__).with_name("inh_accounts_dev_jwks.json")


OFFICIAL_ACCOUNTS_HOSTS = frozenset({"api.innohassle.ru", "p.inh.tatar"})


def _cached_token(path: Path) -> str | None:
    if not path.exists():
        return None
    token = path.read_text()
    payload = jws.extract_compact(token.encode()).payload
    if payload and json.loads(payload)["exp"] > tm.time() + 60:
        return token
    return None


def _save_token(path: Path, token: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(token)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class TelegramInfo(BaseModel):
    id: int
    first_name: str
    last_name: str | None = None
    username: str | None = None
    photo_url: str | None = None
    updated_at: dtm.datetime


class InnopolisInfo(BaseModel):
    email: str
    name: str | None = None
    is_student: bool = False
    is_staff: bool = False
    is_college: bool = False
    updated_at: dtm.datetime


class UserSchema(BaseModel):
    id: str
    innopolis_info: InnopolisInfo
    telegram_info: TelegramInfo | None = None
    innohassle_admin: bool = False

    def user_claims(self) -> UserClaims:
        info, telegram = self.innopolis_info, self.telegram_info
        return UserClaims(
            uid=self.id,
            email=info.email,
            name=info.name,
            telegram_id=telegram.id if telegram else None,
            telegram_username=telegram.username if telegram else None,
            roles=[
                role
                for role, enabled in (
                    (ADMIN_ROLE, self.innohassle_admin),
                    ("staff", info.is_staff),
                    ("student", info.is_student),
                    ("college", info.is_college),
                )
                if enabled
            ],
        )


class InNoHassleAccounts:
    def __init__(
        self,
        *,
        service_name: str,
        environment: str,
        api_url: str = DEFAULT_ACCOUNTS_API_URL,
        api_key: str | SecretStr | None = None,
        local_signing_key: str | SecretStr | None = None,
        logger: logging.Logger | None = None,
    ):
        self.environment = Environment(environment)
        if self.environment.is_deployed and local_signing_key is not None:
            raise ValueError(f"Local signing keys are forbidden in {self.environment}")
        self.service_name = service_name
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key
        self.logger = logger or logging.getLogger(__name__)
        value = local_signing_key.get_secret_value() if isinstance(local_signing_key, SecretStr) else local_signing_key
        self.local_key = OKPKey.import_key(value).as_dict(private=False, kid="local") if value else None
        self.key_set = None
        self._http: httpx.AsyncClient | None = None
        self._last_key_refresh = float("-inf")
        self._refresh_lock = asyncio.Lock()
        self._refresh_failed = False
        self._token_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._user_cache = TTLCache(
            maxsize=_USER_CACHE_MAXSIZE, ttl=_USER_CACHE_TTL_SECONDS, timer=self._user_cache_time
        )
        self._pending_user_requests: dict[str, asyncio.Task[UserSchema | None]] = {}

    def api_key_value(self) -> str | None:
        return self.api_key.get_secret_value() if isinstance(self.api_key, SecretStr) else self.api_key

    def _ensure_http_client(self) -> httpx.AsyncClient:
        if self._http is None:
            key = self.api_key_value()
            self._http = httpx.AsyncClient(
                base_url=self.api_url, headers={"Authorization": f"Bearer {key}"} if key else {}, timeout=8
            )
        return self._http

    async def aclose(self) -> None:
        pending = list(self._pending_user_requests.values())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        self._user_cache.clear()
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    @property
    def key_set(self) -> KeySetSerialization | None:
        return self._jwks

    @key_set.setter
    def key_set(self, jwks: KeySetSerialization | None) -> None:
        keys = jwks["keys"] if jwks is not None else []
        if jwks is not None and not keys:
            raise ValueError("Empty Accounts JWKS")
        if self.local_key:
            keys = [self.local_key, *(key for key in keys if key.get("kid") != "local")]
        self._verification_keys = KeySet.import_key_set({"keys": keys}) if keys else KeySet([])
        self._jwks = jwks

    async def get_key_set(self) -> KeySetSerialization:
        filename = "internal-jwks.json" if self.environment.is_deployed else "dev-jwks.json"
        response = await self._ensure_http_client().get(f"/.well-known/{filename}")
        response.raise_for_status()
        return response.json()

    async def update_key_set(self) -> None:
        official = urlparse(self.api_url).hostname in OFFICIAL_ACCOUNTS_HOSTS
        match self.environment:
            case "development" | "testing" if official and DEV_JWKS_PATH.exists():
                self.key_set = json.loads(await asyncio.to_thread(DEV_JWKS_PATH.read_text))
            case "development" | "testing" if self.local_key:
                self.key_set = None
            case _:
                self.key_set = await self.get_key_set()

    async def _refresh_keys(self) -> None:
        async with self._refresh_lock:
            if tm.monotonic() - self._last_key_refresh < 5:
                if self._refresh_failed:
                    raise VerificationKeysUnavailableError
                return
            self._last_key_refresh = tm.monotonic()
            try:
                self.key_set = await self.get_key_set()
            except (httpx.HTTPError, ValueError, TypeError, KeyError, JoseError) as error:
                self._refresh_failed = True
                self.logger.error("Accounts JWKS refresh failed: %s", type(error).__name__)
                raise VerificationKeysUnavailableError from error
            self._refresh_failed = False

    def _decode(self, token: str) -> jwt.Token:
        return jwt.decode(token, self._verification_keys, algorithms=["Ed25519"])

    async def verify(self, token: str, *, audience: str | None = None) -> Claims | None:
        expected_audience = self.service_name if audience is None else audience
        try:
            try:
                decoded = self._decode(token)
            except InvalidKeyIdError:
                if self.local_key and self.key_set is None:
                    return None
                await self._refresh_keys()
                decoded = self._decode(token)
            kid = decoded.header.get("kid")
            if not isinstance(kid, str) or not kid:
                return None
            if self.local_key and kid == "local":
                issuer = "innohassle-internal-local"
            else:
                issuer = "innohassle-internal" if self.environment.is_deployed else "innohassle-internal-dev"
            payload = decoded.claims
            JWTClaimsRegistry(
                iss={"essential": True, "value": issuer},
                aud={"essential": True, "value": expected_audience},
                exp={"essential": True},
                iat={"essential": True},
            ).validate(payload)
            if payload["aud"] != expected_audience:
                return None
            return parse_claims(payload, expected_audience)
        except (ValueError, TypeError, IndexError, KeyError, JoseError):
            self.logger.warning("Invalid Accounts credential")
            return None

    def get_authorized_client(self) -> httpx.AsyncClient:
        if not self.api_key_value():
            raise ValueError("Accounts API key is not configured")
        return self._ensure_http_client()

    async def dev_internal_token(self, audience: str) -> str:
        if self.environment.is_deployed:
            raise ValueError(f"Development tokens are disabled in {self.environment}")
        key = self.api_key_value()
        if not key:
            raise ValueError("A development API key or an explicit local_token is required")
        # Scope the disk cache to this credential, Accounts endpoint and target service.
        context = json.dumps([self.api_url, audience]).encode()
        fingerprint = hmac.digest(key.encode(), context, "sha256").hex()
        path = Path.home() / ".cache" / "innohassle" / f"{fingerprint}.jwt"
        async with self._token_locks[audience]:
            cached = await asyncio.to_thread(_cached_token, path)
            if cached:
                return cached
            response = await self.get_authorized_client().post("/dev/internal-token", params={"aud": audience})
            response.raise_for_status()
            token = response.json()["access_token"]
            await asyncio.to_thread(_save_token, path, token)
            return token

    def _user_cache_time(self) -> float:
        return tm.monotonic()

    async def _fetch_user(self, client: httpx.AsyncClient, url: str) -> UserSchema | None:
        response = await client.get(url)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        user = UserSchema.model_validate(response.json())
        self._user_cache[url] = user
        return user

    async def _get_user_by_url(self, client: httpx.AsyncClient, url: str) -> UserSchema | None:
        user = self._user_cache.get(url)
        if user is not None:
            return user.model_copy(deep=True)
        pending = self._pending_user_requests.get(url)
        if pending is None:
            pending = asyncio.create_task(self._fetch_user(client, url))
            self._pending_user_requests[url] = pending

            def finish_request(task: asyncio.Task[UserSchema | None]) -> None:
                if self._pending_user_requests.get(url) is task:
                    del self._pending_user_requests[url]
                # Retrieve errors even if every waiter was cancelled; active waiters still receive the exception.
                if not task.cancelled():
                    task.exception()

            pending.add_done_callback(finish_request)
        # Cancelling one caller must not cancel the HTTP request shared by other callers.
        user = await asyncio.shield(pending)
        return user.model_copy(deep=True) if user is not None else None

    async def get_user(
        self,
        innohassle_id: str | None = None,
        email: str | None = None,
        telegram_id: int | None = None,
    ) -> UserSchema | None:
        """Look up another user by ID, email or Telegram ID. Cache successful results for five minutes."""
        client = self.get_authorized_client()
        urls = []
        if innohassle_id:
            urls.append(f"/users/by-id/{innohassle_id}")
        if email:
            urls.append(f"/users/by-innomail/{email}")
        if telegram_id:
            urls.append(f"/users/by-telegram-id/{telegram_id}")
        for url in urls:
            user = await self._get_user_by_url(client, url)
            if user is not None:
                return user
        return None

    async def get_users(self, innohassle_ids: list[str]) -> dict[str, UserSchema | None]:
        """
        Get multiple users by ids.
        """
        client = self.get_authorized_client()
        response = await client.post("/users/by-id/get-bulk", json=innohassle_ids)
        response.raise_for_status()
        return {k: UserSchema.model_validate(v) if v else None for k, v in response.json().items()}

    async def get_sport_token(self, innohassle_id: str) -> str:
        client = self.get_authorized_client()
        response = await client.get("/tokens/generate-sport-token", params={"innohassle_id": innohassle_id})
        response.raise_for_status()
        return response.json()["access_token"]
