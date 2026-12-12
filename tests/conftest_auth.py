import asyncio
import datetime as dtm
import json
import re
from collections.abc import Iterator
from typing import Any, Protocol
from urllib.parse import unquote
from uuid import NAMESPACE_URL, uuid5

import httpx
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from joserfc import jwt
from joserfc.jwk import RSAKey

from tests.conftest_runtime_settings import TEST_INTERNAL_SIGNING_KEY


class MakeUserToken(Protocol):
    def __call__(
        self,
        uid: str,
        email: str,
        telegram_id: int | None = None,
        expires_in_seconds: int = 3600,
    ) -> str: ...


class MakeServiceToken(Protocol):
    def __call__(
        self, scope: str, expires_in_seconds: int = 3600, sub: str = "test-service", *, actor: str | None = None
    ) -> str: ...


@pytest.fixture(scope="session")
def jwt_keypair() -> tuple[RSAKey, RSAKey]:
    private_key_obj = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    private_pem = private_key_obj.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )

    public_pem = private_key_obj.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    return RSAKey.import_key(private_pem), RSAKey.import_key(public_pem)


def actor_fields(user: dict) -> dict:
    info = user.get("innopolis_info") or {}
    telegram = user.get("telegram_info") or {}
    return {
        "name": info.get("name"),
        "telegram_id": telegram.get("id"),
        "telegram_username": telegram.get("username"),
        "roles": [
            role
            for role, enabled in (
                ("innohassle_admin", user.get("innohassle_admin")),
                ("student", info.get("is_student")),
                ("staff", info.get("is_staff")),
            )
            if enabled
        ],
    }


@pytest.fixture(scope="module")
def make_user_token(request, make_internal_token, inh_accounts_mock_users) -> MakeUserToken:
    aud = request.path.parent.name.replace("_", "-")

    def make(uid: str, email: str, telegram_id: int | None = None, expires_in_seconds: int = 3600) -> str:
        fields = actor_fields(inh_accounts_mock_users.get(uid, {}))
        if telegram_id is not None:
            fields["telegram_id"] = telegram_id
        if not re.fullmatch("[a-f0-9]{24}", uid):
            uid = uuid5(NAMESPACE_URL, uid).hex[:24]
        return make_internal_token(aud, uid=uid, email=email, expires_in_seconds=expires_in_seconds, **fields)

    return make


@pytest.fixture(scope="session")
def make_service_token(make_internal_token, inh_accounts_mock_users) -> MakeServiceToken:
    def make(scope: str, expires_in_seconds: int = 3600, sub: str = "test-service", *, actor: str | None = None) -> str:
        user = inh_accounts_mock_users.get(actor, {})
        fields = actor_fields(user) if actor else {}
        if actor:
            fields["email"] = user.get("innopolis_info", {}).get("email", "")
        return make_internal_token(
            scope.partition("/")[0],
            scope=scope,
            sub=sub,
            act_sub=actor or "all",
            expires_in_seconds=expires_in_seconds,
            **fields,
        )

    return make


@pytest.fixture(scope="module")
def auth_header_factory(make_user_token: MakeUserToken):
    def _make(uid: str, email: str, expires_in_seconds: int = 3600) -> dict[str, str]:
        token = make_user_token(
            uid=uid,
            email=email,
            expires_in_seconds=expires_in_seconds,
        )

        return {"Authorization": f"Bearer {token}"}

    return _make


@pytest.fixture(scope="module")
def superadmin_headers(auth_header_factory):
    return auth_header_factory("507f1f77bcf86cd799439051", "admin@innopolis.university")


@pytest.fixture(scope="module")
def user_headers(auth_header_factory):
    return auth_header_factory("507f1f77bcf86cd799439050", "test-user-1@innopolis.university")


@pytest.fixture(scope="session")
def inh_accounts_mock_users() -> dict[str, dict[str, Any]]:
    now = dtm.datetime.now(dtm.UTC).isoformat()

    return {
        "507f1f77bcf86cd799439051": {
            "id": "507f1f77bcf86cd799439051",
            "innopolis_info": {
                "email": "admin@innopolis.university",
                "name": "Test Super Admin",
                "is_student": False,
                "is_staff": True,
                "is_college": False,
                "updated_at": now,
            },
            "innohassle_admin": True,
        },
        "507f1f77bcf86cd799439050": {
            "id": "507f1f77bcf86cd799439050",
            "innopolis_info": {
                "email": "test-user-1@innopolis.university",
                "name": "Test User One",
                "is_student": True,
                "is_staff": False,
                "is_college": False,
                "updated_at": now,
            },
            "telegram_info": {
                "id": 1001,
                "first_name": "Test",
                "last_name": "One",
                "username": "test_user_one",
                "updated_at": now,
            },
            "innohassle_admin": False,
        },
        "507f1f77bcf86cd799439011": {
            "id": "507f1f77bcf86cd799439011",
            "innopolis_info": {
                "email": "guard-author@innopolis.university",
                "name": "Guard Author",
                "is_student": True,
                "is_staff": False,
                "is_college": False,
                "updated_at": now,
            },
            "innohassle_admin": False,
        },
        "507f1f77bcf86cd799439012": {
            "id": "507f1f77bcf86cd799439012",
            "innopolis_info": {
                "email": "guard-other@innopolis.university",
                "name": "Guard Other",
                "is_student": True,
                "is_staff": False,
                "is_college": False,
                "updated_at": now,
            },
            "innohassle_admin": False,
        },
    }


@pytest.fixture(scope="session")
def internal_signing_key():
    return TEST_INTERNAL_SIGNING_KEY


@pytest.fixture(scope="session")
def make_internal_token(internal_signing_key):
    from src.inh_accounts_sdk import service_claims, user_claims

    def make(
        aud,
        *,
        uid=None,
        scope=None,
        act_sub=None,
        sub="test-service",
        issuer="innohassle-internal-dev",
        expires_in_seconds=3600,
        key=None,
        **extra,
    ):
        now = int(dtm.datetime.now(dtm.UTC).timestamp())
        claims = (
            user_claims(uid=uid, **extra)
            if uid
            else service_claims(sub=sub, scope=scope or "", act_sub=act_sub or "", **extra)
        )
        signing_key = key or internal_signing_key
        return jwt.encode(
            {"alg": "Ed25519", "kid": signing_key.kid},
            {**claims, "aud": aud, "iss": issuer, "iat": now, "exp": now + expires_in_seconds},
            signing_key,
            algorithms=["Ed25519"],
        )

    return make


@pytest.fixture(autouse=True, scope="session")
def mock_inh_accounts_http(
    inh_accounts_mock_users: dict[str, dict[str, Any]],
    internal_signing_key,
) -> Iterator[respx.Router]:
    api_url = "https://api.innohassle.ru/accounts/v0"

    def find_by_email(email: str) -> dict[str, Any] | None:
        return next(
            (user for user in inh_accounts_mock_users.values() if user["innopolis_info"]["email"] == email),
            None,
        )

    def find_by_telegram_id(telegram_id: int) -> dict[str, Any] | None:
        return next(
            (
                user
                for user in inh_accounts_mock_users.values()
                if user.get("telegram_info") and user["telegram_info"]["id"] == telegram_id
            ),
            None,
        )

    def response_for_user(user: dict[str, Any] | None) -> httpx.Response:
        if user is None:
            return httpx.Response(404, json={"detail": "Not found"})

        return httpx.Response(200, json=user)

    def get_by_id(request: httpx.Request) -> httpx.Response:
        user_id = request.url.path.rsplit("/", 1)[-1]
        return response_for_user(inh_accounts_mock_users.get(user_id))

    def get_by_email(request: httpx.Request) -> httpx.Response:
        email = unquote(request.url.path.rsplit("/", 1)[-1])
        return response_for_user(find_by_email(email))

    def get_by_telegram_id(request: httpx.Request) -> httpx.Response:
        telegram_id = int(request.url.path.rsplit("/", 1)[-1])
        return response_for_user(find_by_telegram_id(telegram_id))

    def bulk_by_id(request: httpx.Request) -> httpx.Response:
        user_ids = json.loads(request.content.decode() or "[]")
        payload = {user_id: inh_accounts_mock_users.get(user_id) for user_id in user_ids}

        return httpx.Response(200, json=payload)

    with respx.mock(assert_all_mocked=True, assert_all_called=False) as respx_mock:
        respx_mock.get(f"{api_url}/.well-known/dev-jwks.json").mock(
            return_value=httpx.Response(200, json={"keys": [internal_signing_key.as_dict(private=False)]})
        )
        respx_mock.get(f"{api_url}/.well-known/internal-jwks.json").mock(
            return_value=httpx.Response(200, json={"keys": [internal_signing_key.as_dict(private=False)]})
        )

        respx_mock.get(url__regex=rf"{re.escape(api_url)}/users/by-id/.+").mock(side_effect=get_by_id)
        respx_mock.get(url__regex=rf"{re.escape(api_url)}/users/by-innomail/.+").mock(side_effect=get_by_email)
        respx_mock.get(url__regex=rf"{re.escape(api_url)}/users/by-telegram-id/.+").mock(side_effect=get_by_telegram_id)
        respx_mock.post(f"{api_url}/users/by-id/get-bulk").mock(side_effect=bulk_by_id)

        from src.accounts_runtime import start_accounts
        from src.config_root_schema import load_root_settings

        root = load_root_settings()

        async def start_scoped_clients():
            clients = []
            for name in type(root).model_fields:
                service = getattr(root, name)
                if name.endswith("_service") and service is not None:
                    clients.append(await start_accounts(None, name.removesuffix("_service").replace("_", "-"), service))
            return clients

        clients = asyncio.run(start_scoped_clients())
        try:
            yield respx_mock
        finally:

            async def close_scoped_clients():
                for client in clients:
                    await client.aclose()

            asyncio.run(close_scoped_clients())
