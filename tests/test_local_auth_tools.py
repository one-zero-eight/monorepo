"""Local tooling uses the real shared claims/signature code and never needs Accounts access."""

import json
import sys

import pytest
import respx
from joserfc.jwk import OKPKey

from scripts import generate_local_internal_token as tool
from scripts import sync_dev_jwks as sync
from scripts.sync_dev_jwks import validate_dev_jwks
from src.auth import ServiceClaims, UserClaims
from src.config_root_schema import Settings
from src.inh_accounts_sdk import InNoHassleAccounts

UID = "507f1f77bcf86cd799439011"


@pytest.fixture
def local_settings(monkeypatch):
    key = OKPKey.generate_key("Ed25519", {"kid": "local"})
    pem = key.as_pem(private=True).decode()
    root = Settings.model_validate({"environment": "development", "local_signing_key": pem})
    monkeypatch.setattr(tool, "load_root_settings", lambda: root)
    return root, key


@pytest.mark.parametrize(
    "args, user",
    [
        (
            [
                "--uid",
                UID,
                "--email",
                "self@innopolis.university",
                "--name",
                "Local",
                "--telegram-id",
                "1001",
                "--role",
                "student",
            ],
            True,
        ),
        (["--scope", "clubs/s2s", "--act-sub", "all", "--sub", "local/client"], False),
        (
            [
                "--scope",
                "clubs/ai-tools",
                "--act-sub",
                UID,
                "--sub",
                "local/client",
                "--email",
                "self@innopolis.university",
            ],
            False,
        ),
    ],
)
@pytest.mark.asyncio
async def test_local_token_cli_roundtrips_with_scoped_sdk(local_settings, monkeypatch, capsys, args, user):
    root, _ = local_settings
    monkeypatch.setattr(sys, "argv", ["local-token", "clubs", *args])
    tool.main()
    token = capsys.readouterr().out.strip()
    sdk = InNoHassleAccounts(
        service_name="clubs",
        environment="development",
        local_signing_key=root.local_signing_key,
    )
    result = await sdk.verify(token)
    if user:
        assert isinstance(result, UserClaims) and result.uid == UID and result.name == "Local"
    else:
        assert isinstance(result, ServiceClaims) and result.sub == "local/client"
    other = InNoHassleAccounts(
        service_name="events",
        environment="development",
        local_signing_key=root.local_signing_key,
    )
    assert await other.verify(token) is None


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--uid", "not-an-id"],
        ["--uid", UID, "--ttl", "0"],
        ["--scope", "clubs/s2s"],
        ["--scope", "clubs/s2s", "--act-sub", "all", "--sub", UID],
        ["--scope", "events/s2s", "--act-sub", "all", "--sub", "caller"],
        ["--scope", "clubs/unknown", "--act-sub", "all", "--sub", "caller"],
        ["--scope", "clubs/s2s", "--act-sub", "all", "--sub", "caller", "--uid", UID],
    ],
)
def test_invalid_manual_claims_are_not_signed(local_settings, monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["local-token", "clubs", *args])
    with pytest.raises(SystemExit) as error:
        tool.main()
    assert error.value.code == 2


def test_dev_jwks_sync_rejects_private_wrong_curve_empty_and_duplicate_keys():
    key = OKPKey.generate_key("Ed25519", {"kid": "test"})
    public = key.as_dict(private=False)
    assert validate_dev_jwks({"keys": [public]}) == {"keys": [public]}
    for value in (
        {"keys": []},
        {"keys": [None]},
        {"keys": [key.as_dict(private=True)]},
        {"keys": [{**public, "crv": "X25519"}]},
        {"keys": [{**public, "kid": None}]},
        {"keys": [public, public]},
    ):
        with pytest.raises(ValueError):
            validate_dev_jwks(value)


def test_production_validation_never_echoes_local_private_key():
    pem = OKPKey.generate_key("Ed25519").as_pem(private=True).decode()
    with pytest.raises(ValueError) as error:
        Settings.model_validate({"environment": "production", "local_signing_key": pem})
    assert pem not in str(error.value) and "BEGIN PRIVATE KEY" not in str(error.value)


@pytest.mark.parametrize("output", list(sync.OUTPUT_PATHS))
def test_jwks_sync_writes_only_the_selected_public_asset(output, tmp_path, monkeypatch):
    paths = {name: tmp_path / name for name in sync.OUTPUT_PATHS}
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sync, "OUTPUT_PATHS", paths)
    monkeypatch.setattr(sys, "argv", ["sync", "--api-url", "https://p.inh.tatar/accounts/v0", "--output", output])
    key = OKPKey.generate_key("Ed25519", {"kid": "fixture"})
    data = {"keys": [key.as_dict(private=False)]}
    with respx.mock(assert_all_mocked=True) as boundary:
        boundary.get("https://p.inh.tatar/accounts/v0/.well-known/dev-jwks.json").respond(200, json=data)
        sync.main()
    assert json.loads(paths[output].read_text()) == data
    assert all(not path.exists() for name, path in paths.items() if name != output)


@pytest.mark.parametrize(
    "output", ["../settings.yaml", "/outside/settings.yaml", "src/../../settings.yaml", "settings.yaml"]
)
def test_jwks_sync_rejects_arbitrary_output_before_http(output, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["sync", "--output", output])
    with respx.mock(assert_all_mocked=True, assert_all_called=False), pytest.raises(SystemExit) as error:
        sync.main()
    assert error.value.code == 2


def test_jwks_sync_refuses_an_asset_symlink_without_overwriting_target(tmp_path, monkeypatch):
    target = tmp_path / "settings.yaml"
    target.write_text("must stay unchanged")
    output = tmp_path / "inh_accounts_dev_jwks.json"
    output.symlink_to(target)
    monkeypatch.setattr(sync, "OUTPUT_PATHS", {"inh_accounts_dev_jwks.json": output})
    monkeypatch.setattr(sys, "argv", ["sync", "--output", "inh_accounts_dev_jwks.json"])
    with respx.mock(assert_all_mocked=True, assert_all_called=False), pytest.raises(SystemExit) as error:
        sync.main()
    assert error.value.code == 2 and target.read_text() == "must stay unchanged"
