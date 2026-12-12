"""Accounts API and internal token verification."""

import asyncio
import base64
import datetime as dtm
import hmac
import json
import logging
import os
import tempfile
import time as tm
from collections import OrderedDict
from pathlib import Path
from threading import Lock
from urllib.parse import urlparse

import httpx
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet, KeySetSerialization, OKPKey
from joserfc.jwt import JWTClaimsRegistry
from pydantic import BaseModel, SecretStr

from src.auth.claims import Claims, UserClaims, parse_claims

_USER_CACHE_TTL_SECONDS = 300
_USER_CACHE_MAXSIZE = 1024
_DEV_JWKS_PATH = Path(__file__).with_name("inh_accounts_dev_jwks.json")


def _peek(token: str, part: int) -> dict:
    value = token.split(".")[part]
    result = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
    if not isinstance(result, dict):
        raise TypeError("Invalid JWT object")
    return result


def user_claims(
    *,
    uid: str,
    email: str = "",
    name: str | None = None,
    telegram_id: int | None = None,
    telegram_username: str | None = None,
    roles: list[str] | None = None,
) -> dict:
    return {
        "sub": uid,
        "uid": uid,
        "email": email,
        "name": name,
        "telegram_id": telegram_id,
        "telegram_username": telegram_username,
        "roles": roles or [],
    }


def service_claims(*, sub: str, scope: str, act_sub: str, **actor) -> dict:
    return {"sub": sub, "scope": scope, "act_sub": act_sub, **actor}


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
                    ("innohassle_admin", self.innohassle_admin),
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
        api_url: str = "https://api.innohassle.ru/accounts/v0",
        api_key: str | SecretStr | None = None,
        local_signing_key: str | SecretStr | None = None,
        logger: logging.Logger | None = None,
    ):
        if environment not in {"production", "development", "testing"}:
            raise ValueError("Unknown environment")
        if environment == "production" and local_signing_key is not None:
            raise ValueError("Local signing keys are forbidden in production")
        self.service_name = service_name
        self.environment = environment
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key
        self.logger = logger or logging.getLogger(__name__)
        self.key_set: KeySetSerialization | None = None
        value = local_signing_key.get_secret_value() if isinstance(local_signing_key, SecretStr) else local_signing_key
        self.local_key = OKPKey.import_key(value).as_dict(private=False, kid="local") if value else None
        self._http: httpx.AsyncClient | None = None
        self._last_key_refresh = float("-inf")
        self._refresh_lock = asyncio.Lock()
        self._user_cache: OrderedDict[str, tuple[float, UserSchema]] = OrderedDict()
        self._user_cache_lock = Lock()
        self._pending_user_requests: dict[tuple[asyncio.AbstractEventLoop, str], asyncio.Task[UserSchema | None]] = {}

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
        pending = [
            task for (loop, _), task in list(self._pending_user_requests.items()) if loop is asyncio.get_running_loop()
        ]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        with self._user_cache_lock:
            self._user_cache.clear()
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def get_key_set(self) -> KeySetSerialization:
        filename = "internal-jwks.json" if self.environment == "production" else "dev-jwks.json"
        response = await self._ensure_http_client().get(f"/.well-known/{filename}")
        response.raise_for_status()
        result: KeySetSerialization = response.json()
        KeySet.import_key_set(result)
        return result

    async def update_key_set(self) -> None:
        # Only the official Accounts may use the committed development trust root.
        if (
            self.environment != "production"
            and urlparse(self.api_url).hostname in {"api.innohassle.ru", "p.inh.tatar"}
            and _DEV_JWKS_PATH.exists()
        ):
            self.key_set = json.loads(await asyncio.to_thread(_DEV_JWKS_PATH.read_text))
        elif self.environment == "production" or not self.local_key:
            self.key_set = await self.get_key_set()
        if self.key_set is not None:
            KeySet.import_key_set(self.key_set)

    async def verify(self, token: str) -> Claims | None:
        try:
            header = _peek(token, 0)
            kid = header.get("kid")
            if header.get("alg") != "Ed25519" or not isinstance(kid, str) or not kid:
                return None
            keys: KeySetSerialization | None
            if kid == "local" and self.local_key:
                keys = {"keys": [self.local_key]}
                issuer = "innohassle-internal-local"
            else:
                issuer = "innohassle-internal" if self.environment == "production" else "innohassle-internal-dev"
                if not any(k.get("kid") == kid for k in (self.key_set or {}).get("keys", [])):
                    async with self._refresh_lock:
                        if tm.monotonic() - self._last_key_refresh >= 5:
                            self._last_key_refresh = tm.monotonic()
                            self.key_set = await self.get_key_set()
                keys = self.key_set
            if keys is None:
                return None
            payload = jwt.decode(token, KeySet.import_key_set(keys), algorithms=["Ed25519"]).claims
            JWTClaimsRegistry(
                iss={"essential": True, "value": issuer},
                aud={"essential": True, "value": self.service_name},
                exp={"essential": True},
                iat={"essential": True},
            ).validate(payload)
            if payload["aud"] != self.service_name:
                return None
            return parse_claims(payload, self.service_name)
        except (ValueError, TypeError, IndexError, KeyError, httpx.HTTPError, JoseError):
            self.logger.warning("Invalid Accounts credential or unavailable verification keys")
            return None

    def get_authorized_client(self) -> httpx.AsyncClient:
        if not self.api_key_value():
            raise ValueError("Accounts API key is not configured")
        return self._ensure_http_client()

    async def dev_internal_token(self, audience: str) -> str:
        if self.environment == "production":
            raise ValueError("Development tokens are disabled in production")
        # Cache by Accounts, audience and an opaque keyed fingerprint; never put the API key in a path.
        key = self.api_key_value()
        if not key:
            raise ValueError("A development API key or an explicit local_token is required")
        # Domain-separated HMAC with the random API key creates a cache identifier, not a password verifier.
        cache_id = hmac.digest(key.encode(), f"inh-dev-cache|{self.api_url}|{audience}".encode(), "sha256").hex()
        path = Path.home() / ".cache" / "innohassle" / (cache_id + ".jwt")

        def read_cached():
            return path.read_text() if path.exists() else None

        cached = await asyncio.to_thread(read_cached)
        if cached and _peek(cached, 1).get("exp", 0) > tm.time() + 60:
            return cached
        response = await self.get_authorized_client().post("/dev/internal-token", params={"aud": audience})
        response.raise_for_status()
        token = response.json()["access_token"]

        def write_cached():
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
                temporary_path = Path(stream.name)
                try:
                    stream.write(token)
                    stream.close()
                    os.replace(temporary_path, path)
                finally:
                    temporary_path.unlink(missing_ok=True)

        await asyncio.to_thread(write_cached)
        return token

    def _user_cache_time(self) -> float:
        return tm.monotonic()

    def _get_cached_user(self, url: str) -> UserSchema | None:
        with self._user_cache_lock:
            cached = self._user_cache.get(url)
            if cached is None:
                return None
            expires_at, user = cached
            if expires_at <= self._user_cache_time():
                del self._user_cache[url]
                return None
            self._user_cache.move_to_end(url)
            return user

    async def _fetch_user(self, client: httpx.AsyncClient, url: str) -> UserSchema | None:
        response = await client.get(url)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        user = UserSchema.model_validate(response.json())
        now = self._user_cache_time()
        with self._user_cache_lock:
            # Discard expired entries before evicting any live least-recently-used entry.
            if len(self._user_cache) >= _USER_CACHE_MAXSIZE:
                expired = [key for key, (expires_at, _) in self._user_cache.items() if expires_at <= now]
                for key in expired:
                    del self._user_cache[key]
            self._user_cache[url] = (now + _USER_CACHE_TTL_SECONDS, user)
            self._user_cache.move_to_end(url)
            while len(self._user_cache) > _USER_CACHE_MAXSIZE:
                self._user_cache.popitem(last=False)
        return user

    async def _get_user_by_url(self, client: httpx.AsyncClient, url: str) -> UserSchema | None:
        user = self._get_cached_user(url)
        if user is not None:
            return user.model_copy(deep=True)
        # A shared SDK can be used by multiple application/test loops; never await a task from another loop.
        key = (asyncio.get_running_loop(), url)
        pending = self._pending_user_requests.get(key)
        if pending is None:
            pending = asyncio.create_task(self._fetch_user(client, url))
            self._pending_user_requests[key] = pending

            def finish_request(task: asyncio.Task[UserSchema | None]) -> None:
                if self._pending_user_requests.get(key) is task:
                    del self._pending_user_requests[key]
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
