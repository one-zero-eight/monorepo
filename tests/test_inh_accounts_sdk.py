"""Environment/audience isolation, key rotation, credential kinds and local caller selection."""

import asyncio
import base64
import datetime as dtm
import json

import httpx
import pytest
import respx
from joserfc import jwt
from joserfc.jwk import KeySet, OKPKey
from pydantic import SecretStr

from src.auth import ServiceClaims, UserClaims
from src.auth.errors import VerificationKeysUnavailableError
from src.auth.service_to_service import ServiceToServiceAuth
from src.common_config import ServiceToServiceSettings
from src.inh_accounts_sdk import InNoHassleAccounts
from src.logging_ import logger

UID = "507f1f77bcf86cd799439011"


@pytest.fixture
def accounts(internal_signing_key):
    sdk = InNoHassleAccounts(
        service_name="clubs",
        logger=logger,
        environment="development",
        api_url="https://sdk.test/accounts/v0",
    )
    sdk.key_set = {"keys": [internal_signing_key.as_dict(private=False)]}
    return sdk


@pytest.mark.asyncio
async def test_user_and_service_contexts_use_uid_or_act_sub_not_subject(accounts, make_internal_token):
    user = await accounts.verify(make_internal_token("clubs", uid=UID, name="Self", roles=["student"]))
    assert isinstance(user, UserClaims) and user.uid == UID and user.roles == ["student"]
    token = make_internal_token(
        "clubs",
        scope="clubs/ai-tools",
        act_sub=UID,
        sub="arbitrary-label",
        email="self@innopolis.university",
        roles=["student", "innohassle_admin"],
    )
    service = await accounts.verify(token)
    assert isinstance(service, ServiceClaims) and service.sub == "arbitrary-label"
    assert service.actor is not None and service.actor.uid == UID
    assert service.actor.roles == ["student", "innohassle_admin"]


@pytest.mark.parametrize("aud", ["events", ["clubs", "events"], None])
@pytest.mark.asyncio
async def test_other_or_multiple_audiences_rejected(accounts, make_internal_token, aud):
    assert await accounts.verify(make_internal_token(aud, uid=UID)) is None


@pytest.mark.parametrize("issuer", ["innohassle-internal", "innohassle-internal-local", "unknown", None])
@pytest.mark.asyncio
async def test_development_cannot_accept_production_or_unconfigured_local_issuer(accounts, make_internal_token, issuer):
    assert await accounts.verify(make_internal_token("clubs", uid=UID, issuer=issuer)) is None


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.asyncio
async def test_deployed_service_cannot_accept_development_even_with_same_verification_key(
    internal_signing_key, make_internal_token, environment
):
    sdk = InNoHassleAccounts(service_name="clubs", environment=environment, logger=logger)
    sdk.key_set = {"keys": [internal_signing_key.as_dict(private=False)]}
    assert await sdk.verify(make_internal_token("clubs", uid=UID)) is None
    assert await sdk.verify(make_internal_token("clubs", uid=UID, issuer="innohassle-internal")) is not None


@pytest.mark.parametrize("act_sub", [None, "", "not-an-id", "507F1F77BCF86CD799439011", 12])
@pytest.mark.asyncio
async def test_service_requires_all_or_canonical_actor(accounts, make_internal_token, act_sub):
    assert await accounts.verify(make_internal_token("clubs", scope="clubs/s2s", act_sub=act_sub)) is None


@pytest.mark.asyncio
async def test_signature_expiration_and_foreign_scopes_rejected(accounts, make_internal_token):
    assert await accounts.verify(make_internal_token("clubs", uid=UID, expires_in_seconds=-1)) is None
    other = OKPKey.generate_key("Ed25519", {"kid": "test-internal"})
    assert await accounts.verify(make_internal_token("clubs", uid=UID, key=other)) is None
    assert await accounts.verify(make_internal_token("clubs", scope="events/s2s", act_sub="all")) is None
    assert await accounts.verify(make_internal_token("clubs", scope="clubs/s2s", act_sub="all", sub=UID)) is None
    assert await accounts.verify('{"innohassle_id":"developer","email":"self@example.com"}') is None


@pytest.mark.asyncio
async def test_missing_required_signed_claims_are_rejected(accounts, internal_signing_key):
    now = int(dtm.datetime.now(dtm.UTC).timestamp())
    base = {
        "typ": "service",
        "sub": "caller",
        "scope": "clubs/s2s",
        "act_sub": "all",
        "iss": "innohassle-internal-dev",
        "aud": "clubs",
        "iat": now,
        "exp": now + 3600,
    }
    for typ in ("user", "tv", "unknown"):
        token = jwt.encode(
            {"alg": "Ed25519", "kid": internal_signing_key.kid},
            {**base, "typ": typ},
            internal_signing_key,
            algorithms=["Ed25519"],
        )
        assert await accounts.verify(token) is None
    for name in ("typ", "iss", "aud", "iat", "exp", "act_sub"):
        token = jwt.encode(
            {"alg": "Ed25519", "kid": internal_signing_key.kid},
            {k: v for k, v in base.items() if k != name},
            internal_signing_key,
            algorithms=["Ed25519"],
        )
        assert await accounts.verify(token) is None


@pytest.mark.asyncio
async def test_verification_reuses_keys_and_rejects_empty_rotation(accounts, make_internal_token, monkeypatch):
    token = make_internal_token("clubs", uid=UID)
    with pytest.raises(ValueError, match="Empty Accounts JWKS"):
        accounts.key_set = {"keys": []}
    monkeypatch.setattr(KeySet, "import_key_set", lambda *_: pytest.fail("reimported unchanged keys"))
    assert isinstance(await accounts.verify(token), UserClaims)
    assert isinstance(await accounts.verify(token), UserClaims)


@pytest.mark.asyncio
async def test_unknown_kid_refreshes_jwks_before_accepting_rotation(accounts, make_internal_token):
    new = OKPKey.generate_key("Ed25519", {"kid": "rotated"})
    token = make_internal_token("clubs", uid=UID, key=new)
    with respx.mock(assert_all_mocked=True, assert_all_called=True) as boundary:
        route = boundary.get(accounts.api_url + "/.well-known/dev-jwks.json").respond(
            200, json={"keys": [new.as_dict(private=False)]}
        )
        assert isinstance(await accounts.verify(token), UserClaims)
        assert isinstance(await accounts.verify(token), UserClaims)
        assert route.call_count == 1
    await accounts.aclose()


@pytest.mark.asyncio
async def test_unknown_kid_is_rejected_if_accounts_unavailable(accounts, make_internal_token):
    new = OKPKey.generate_key("Ed25519", {"kid": "rotated"})
    with respx.mock(assert_all_mocked=True) as boundary:
        boundary.get(accounts.api_url + "/.well-known/dev-jwks.json").respond(503)
        for _ in range(2):
            with pytest.raises(VerificationKeysUnavailableError):
                await accounts.verify(make_internal_token("clubs", uid=UID, key=new))
        assert len(boundary.calls) == 1
    await accounts.aclose()


@pytest.mark.asyncio
async def test_rs256_is_never_accepted(accounts, jwt_keypair):
    token = jwt.encode(
        {"alg": "RS256", "kid": "public"}, {"uid": UID, "sub": UID, "email": "me@example.com"}, jwt_keypair[0]
    )
    assert await accounts.verify(token) is None


@pytest.mark.asyncio
async def test_local_signing_key_is_development_only(make_internal_token):
    key = OKPKey.generate_key("Ed25519", {"kid": "local"})
    pem = key.as_pem(private=True).decode()
    with pytest.raises(ValueError, match="forbidden"):
        InNoHassleAccounts(service_name="clubs", environment="production", local_signing_key=pem)
    sdk = InNoHassleAccounts(service_name="clubs", environment="development", local_signing_key=pem)
    token = make_internal_token("clubs", uid=UID, key=key, issuer="innohassle-internal-local")
    assert isinstance(await sdk.verify(token), UserClaims)
    assert await sdk.verify(make_internal_token("events", uid=UID, key=key, issuer="innohassle-internal-local")) is None


@pytest.mark.asyncio
async def test_service_to_service_auth_uses_api_key_for_gateway_and_explicit_token_locally(
    accounts, make_internal_token
):
    local = make_internal_token(
        "printers", scope="printers/bot", act_sub=UID, email="user@example.org", telegram_id=101
    )
    accounts.api_key = "inh_svc_dev_example"
    for url, expected in [
        ("https://api.innohassle.ru/printers/v0", "inh_svc_dev_example"),
        ("https://p.inh.tatar/printers/v0", "inh_svc_dev_example"),
        ("http://127.0.0.1:8014", local),
    ]:
        auth = ServiceToServiceAuth(
            accounts, ServiceToServiceSettings(api_url=url, local_token=SecretStr(local)), audience="printers"
        )
        async with httpx.AsyncClient(
            auth=auth, transport=httpx.MockTransport(lambda req: httpx.Response(200))
        ) as client:
            request = (await client.get(url, headers={"X-Telegram-User-Id": "101"})).request
            assert request.headers["Authorization"] == f"Bearer {expected}"
            assert ("X-Telegram-User-Id" in request.headers) == (expected != local)


@pytest.mark.asyncio
async def test_local_service_dev_token_is_cached_on_disk(accounts, make_internal_token, monkeypatch, tmp_path):
    from pathlib import Path

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    accounts.api_key = "inh_svc_dev_example"
    token = make_internal_token("clubs", scope="clubs/s2s", act_sub=UID)
    with respx.mock(assert_all_mocked=True) as boundary:
        route = boundary.post(accounts.api_url + "/dev/internal-token", params={"aud": "clubs"}).respond(
            200, json={"access_token": token}
        )
        assert await accounts.dev_internal_token("clubs") == token
        assert await accounts.dev_internal_token("clubs") == token
        assert route.call_count == 1
        files = list((tmp_path / ".cache/innohassle").glob("*.jwt"))
        assert len(files) == 1 and files[0].stat().st_mode & 0o777 == 0o600

        other = make_internal_token("clubs", scope="clubs/s2s", act_sub="507f1f77bcf86cd799439012")
        route.respond(200, json={"access_token": other})
        accounts.api_key = "inh_svc_dev_other"
        assert await accounts.dev_internal_token("clubs") == other
        accounts.api_key = "inh_svc_dev_example"
        assert await accounts.dev_internal_token("clubs") == token
        assert route.call_count == 2
    await accounts.aclose()


@pytest.mark.asyncio
async def test_local_signing_key_startup_never_contacts_accounts(make_internal_token):
    key = OKPKey.generate_key("Ed25519", {"kid": "local"})
    sdk = InNoHassleAccounts(
        service_name="clubs",
        environment="development",
        api_url="https://offline.invalid",
        local_signing_key=key.as_pem(private=True).decode(),
    )
    with respx.mock(assert_all_mocked=True, assert_all_called=False):
        await sdk.update_key_set()
        token = make_internal_token("clubs", uid=UID, key=key, issuer="innohassle-internal-local")
        assert isinstance(await sdk.verify(token), UserClaims)
    await sdk.aclose()


@pytest.mark.asyncio
async def test_official_committed_dev_jwks_is_sufficient_offline(
    monkeypatch, tmp_path, internal_signing_key, make_internal_token
):
    import src.inh_accounts_sdk as module

    path = tmp_path / "dev-jwks.json"
    path.write_text(json.dumps({"keys": [internal_signing_key.as_dict(private=False)]}))
    monkeypatch.setattr(module, "DEV_JWKS_PATH", path)
    sdk = InNoHassleAccounts(service_name="clubs", environment="development")
    with respx.mock(assert_all_mocked=True, assert_all_called=False):
        await sdk.update_key_set()
        assert isinstance(await sdk.verify(make_internal_token("clubs", uid=UID)), UserClaims)
    await sdk.aclose()


@pytest.mark.asyncio
async def test_non_object_and_missing_jwt_headers_are_rejected_without_exceptions(accounts):
    def b64(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    for header in ([], None, 123, {"alg": "Ed25519"}, {"alg": "none", "kid": "test-internal"}):
        token = b64(header) + "." + b64({}) + ".invalid"
        assert await accounts.verify(token) is None


@pytest.mark.parametrize("sub", [None, "507f1f77bcf86cd799439057"])
@pytest.mark.asyncio
async def test_internal_user_subject_cannot_disagree_with_uid(accounts, internal_signing_key, sub):
    now = dtm.datetime.now(dtm.UTC)
    claims = {
        "typ": "user",
        "uid": UID,
        "sub": sub,
        "email": "self@innopolis.university",
        "iss": "innohassle-internal-dev",
        "aud": "clubs",
        "iat": now,
        "exp": now + dtm.timedelta(hours=1),
    }
    if sub is None:
        claims.pop("sub")
    token = jwt.encode(
        {"alg": "Ed25519", "kid": internal_signing_key.kid}, claims, internal_signing_key, algorithms=["Ed25519"]
    )
    assert await accounts.verify(token) is None


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.asyncio
async def test_deployed_service_cannot_send_api_keys_directly_to_a_service(environment):
    sdk = InNoHassleAccounts(service_name="clubs", environment=environment, api_key="fixture-key")
    with pytest.raises(ValueError, match="gateway"):
        ServiceToServiceAuth(sdk, ServiceToServiceSettings(api_url="http://events-api:8000"), audience="events")


@pytest.mark.asyncio
async def test_concurrent_dev_refreshes_leave_one_complete_private_cache_file(
    accounts, make_internal_token, monkeypatch, tmp_path
):
    from pathlib import Path

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    accounts.api_key = "fixture-development-key"
    token = make_internal_token("clubs", scope="clubs/s2s", act_sub=UID)
    with respx.mock(assert_all_mocked=True) as boundary:
        boundary.post(accounts.api_url + "/dev/internal-token", params={"aud": "clubs"}).respond(
            200, json={"access_token": token}
        )
        tokens = await asyncio.gather(*(accounts.dev_internal_token("clubs") for _ in range(12)))
        assert tokens == [token] * 12
        assert len(boundary.calls) == 1
    files = list((tmp_path / ".cache/innohassle").iterdir())
    assert len(files) == 1 and files[0].read_text() == token
    assert files[0].stat().st_mode & 0o777 == 0o600
    await accounts.aclose()


@pytest.mark.asyncio
async def test_production_rotation_to_local_named_kid_still_refreshes(internal_signing_key, make_internal_token):
    rotated = OKPKey.generate_key("Ed25519", {"kid": "local"})
    sdk = InNoHassleAccounts(
        service_name="clubs", environment="production", api_url="https://rotation.test/accounts/v0", logger=logger
    )
    sdk.key_set = {"keys": [internal_signing_key.as_dict(private=False)]}
    token = make_internal_token("clubs", uid=UID, key=rotated, issuer="innohassle-internal")
    with respx.mock(assert_all_mocked=True) as boundary:
        boundary.get(sdk.api_url + "/.well-known/internal-jwks.json").respond(
            200, json={"keys": [rotated.as_dict(private=False)]}
        )
        assert isinstance(await sdk.verify(token), UserClaims)
    await sdk.aclose()


@pytest.mark.asyncio
async def test_service_to_service_auth_refuses_different_origin(accounts):
    auth = ServiceToServiceAuth(
        accounts, ServiceToServiceSettings(api_url="https://api.innohassle.ru/clubs/v0"), audience="clubs"
    )
    async with httpx.AsyncClient(auth=auth, transport=httpx.MockTransport(lambda req: httpx.Response(200))) as client:
        with pytest.raises(ValueError, match="different origin"):
            await client.get("https://other.test/clubs/v0")


@pytest.mark.asyncio
async def test_direct_delegation_checks_the_signed_token_owner(accounts, make_internal_token):
    token = make_internal_token(
        "room-booking", scope="room-booking/book-for-user", act_sub=UID, email="user@example.org"
    )
    url = "http://localhost:8008"
    auth = ServiceToServiceAuth(
        accounts, ServiceToServiceSettings(api_url=url, local_token=SecretStr(token)), audience="room-booking"
    )
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(200)

    async with httpx.AsyncClient(auth=auth, transport=httpx.MockTransport(respond)) as http:
        await http.post(url, headers={"X-Innohassle-User-Id": UID})
        with pytest.raises(ValueError, match="does not match"):
            await http.post(url, headers={"X-Innohassle-User-Id": "507f1f77bcf86cd799439099"})
    assert len(sent) == 1
    assert sent[0].headers["Authorization"] == f"Bearer {token}"
    assert "X-Innohassle-User-Id" not in sent[0].headers
