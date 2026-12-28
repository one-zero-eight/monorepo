import argparse
import getpass
import json
import secrets
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

BASE_DIR = Path(__file__).resolve().parents[1]
SETTINGS_TEMPLATE = BASE_DIR / "settings.example.yaml"
SETTINGS_FILE = BASE_DIR / "settings.yaml"
PRE_COMMIT_CONFIG = BASE_DIR / ".pre-commit-config.yaml"
ACCOUNTS_TOKEN_URL = (
    "https://api.innohassle.ru/accounts/v0/tokens/"  # noqa: S105
    "generate-service-token?sub=monorepo-local-dev&scopes=users:me&scopes=sport:me"
)
PLACEHOLDER = "change-me"


def is_placeholder(value: object) -> bool:
    if value in ("", "...", PLACEHOLDER):
        return True
    return isinstance(value, str) and (value.startswith(PLACEHOLDER) or value.endswith(":change-me"))


def needs_user_secret(value: object) -> bool:
    return value is None or is_placeholder(value)


def get_settings() -> dict[str, Any]:
    """
    Load and return the settings from `settings.yaml` if it exists.
    """
    if not SETTINGS_FILE.exists():
        raise RuntimeError("❌ No `settings.yaml` found.")

    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception as e:
        raise RuntimeError("❌ No `settings.yaml` found.") from e


def update_secrets(values: dict[str, str]) -> None:
    """Edit specific YAML scalars, preserving comments and unrelated placeholders."""
    if not values:
        return
    text = SETTINGS_FILE.read_text(encoding="utf-8")
    root = yaml.compose(text)
    edits = []
    for path, value in values.items():
        node = root
        for key in path.split("."):
            if not isinstance(node, yaml.MappingNode):
                raise TypeError(f"Expected a mapping for {path}")
            node = next((v for k, v in node.value if k.value == key), None)
        if not isinstance(node, yaml.ScalarNode) or node.start_mark is None or node.end_mark is None:
            raise ValueError(f"Expected a scalar for {path}")
        start, end = node.start_mark.index, node.end_mark.index
        edits.append((start, end, (" " if start == end else "") + json.dumps(value)))
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    yaml.safe_load(text)  # Reject invalid edits before writing local credentials.
    SETTINGS_FILE.write_text(text, encoding="utf-8")  # codeql[py/clear-text-storage-sensitive-data]


def iter_placeholder_paths(value: object, prefix: str = "") -> Iterator[str]:
    if isinstance(value, dict):
        for key, nested in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            yield from iter_placeholder_paths(nested, path)
        return

    if isinstance(value, list):
        for index, nested in enumerate(value):
            yield from iter_placeholder_paths(nested, f"{prefix}[{index}]")
        return

    if is_placeholder(value):
        yield prefix


def ensure_settings_file() -> None:
    """
    Ensure `settings.yaml` exists. If not, copy `settings.example.yaml`.
    """
    if not SETTINGS_TEMPLATE.exists():
        print("❌ No `settings.example.yaml` found. Skipping copying.")
        return

    if SETTINGS_FILE.exists():
        print("✅ `settings.yaml` exists.")
        return

    shutil.copy(SETTINGS_TEMPLATE, SETTINGS_FILE)
    print(f"✅ Copied `{SETTINGS_TEMPLATE}` to `{SETTINGS_FILE}`")


def fill_auto_generated_secrets() -> None:
    settings = get_settings()
    replacements: dict[str, str] = {}

    forms_service = settings.get("forms_service") or {}
    links = forms_service.get("links") or {}
    if is_placeholder(links.get("signature_secret")):
        replacements["forms_service.links.signature_secret"] = secrets.token_urlsafe(32)

    for section in ("room_booking_service", "music_room_service"):
        service = settings.get(section) or {}
        if "api_key" in service and needs_user_secret(service["api_key"]):
            replacements[f"{section}.api_key"] = secrets.token_urlsafe(24)
    update_secrets(replacements)
    for path in replacements:
        print(f"Generated {path}")


def configure_bot(service: str) -> None:
    from aiogram.utils.token import validate_token

    settings = get_settings()
    sections = (f"{service}_service", f"{service}_bot_service")
    tokens = {name: settings[name]["bot_token"] for name in sections}
    existing = {token for token in tokens.values() if not needs_user_secret(token)}
    if len(existing) > 1:
        raise ValueError(f"{service} API and bot tokens differ. Resolve the mismatch in settings.yaml.")
    token = (
        existing.pop() if existing else getpass.getpass(f"{service} token from @BotFather (Enter to skip): ").strip()
    )
    if token:
        validate_token(token)
        update_secrets({f"{name}.bot_token": token for name, old in tokens.items() if needs_user_secret(old)})


def check_and_prompt_api_jwt_token() -> None:
    """
    Check if `accounts.api_jwt_token` is set in `settings.yaml`.
    Prompt the user to set it if it is missing, allow them to input it,
    and open the required URL in the default web browser.
    """
    import webbrowser

    settings = get_settings()
    accounts = settings.get("accounts", {})
    api_jwt_token = accounts.get("api_jwt_token")

    if not needs_user_secret(api_jwt_token):
        print("✅ `accounts.api_jwt_token` is specified.")
        return

    print("⚠️ `accounts.api_jwt_token` is missing in `settings.yaml`.")
    print(f"  ➡️ Opening the following URL to generate a token:\n  {ACCOUNTS_TOKEN_URL}")

    webbrowser.open(ACCOUNTS_TOKEN_URL)

    token = getpass.getpass("  🔑 Please paste the generated token (Enter to skip): ").strip()

    if not token:
        print("  ⚠️ Token was not provided. Please manually update `settings.yaml` later.")
        print(f"  ➡️ Refer to the URL: {ACCOUNTS_TOKEN_URL}")
        return

    update_secrets({"accounts.api_jwt_token": token})


def warn_remaining_placeholders() -> None:
    settings = get_settings()
    paths = list(iter_placeholder_paths(settings))
    if not paths:
        return

    print("⚠️ Replace remaining `change-me` placeholders before using these settings:")
    for path in paths:
        print(f"  - {path}")


def prepare() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--music-room", action="store_true", help="Configure the Music Room Telegram token")
    parser.add_argument("--printers", action="store_true", help="Configure the Printers Telegram token")
    args = parser.parse_args()
    ensure_settings_file()
    fill_auto_generated_secrets()
    check_and_prompt_api_jwt_token()
    if args.music_room:
        configure_bot("music_room")
    if args.printers:
        configure_bot("printers")
    warn_remaining_placeholders()


if __name__ == "__main__":
    prepare()
