import secrets
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from src.auth.scopes import ServiceScope

BASE_DIR = Path(__file__).resolve().parents[1]
SETTINGS_TEMPLATE = BASE_DIR / "settings.example.yaml"
SETTINGS_FILE = BASE_DIR / "settings.yaml"
PRE_COMMIT_CONFIG = BASE_DIR / ".pre-commit-config.yaml"
# Minimum outgoing grants per process. Self-profile and roles are signed claims, not lookups.
PROCESS_SCOPES: dict[str, tuple[str, ...]] = {
    "schedule_service": (
        "accounts/issue-sport-token",
        ServiceScope.SCHEDULE_ASSISTANT_S2S,
        ServiceScope.ROOM_BOOKING_S2S,
        ServiceScope.EVENTS_S2S,
        ServiceScope.MUSIC_ROOM_S2S,
    ),
    "schedule_assistant_service": (ServiceScope.ROOM_BOOKING_S2S,),
    "room_booking_service": ("accounts/read-users",),
    "events_service": ("accounts/read-users", ServiceScope.CLUBS_S2S),
    "when2meet_service": ("accounts/read-users", ServiceScope.ROOM_BOOKING_BOOK_FOR_USER),
    "music_room_service": (ServiceScope.MUSIC_ROOM_BOT_S2S,),
    "music_room_bot_service": (ServiceScope.MUSIC_ROOM_BOT, ServiceScope.MUSIC_ROOM_S2S),
    "printers_bot_service": (ServiceScope.PRINTERS_BOT,),
    "clubs_service": ("accounts/read-users",),
    "board_games_service": ("accounts/read-users",),
    "tabletennis_service": ("accounts/read-users",),
}


PLACEHOLDER = "change-me"


def is_placeholder(value: object) -> bool:
    if value in ("", "...", PLACEHOLDER):
        return True
    return isinstance(value, str) and value.startswith(PLACEHOLDER)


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


def replace_settings_text(replacements: list[tuple[str, str]]) -> bool:
    with open(SETTINGS_FILE, encoding="utf-8") as f:
        text = f.read()

    updated = False
    for old, new in replacements:
        if old not in text:
            continue
        text = text.replace(old, new, 1)
        updated = True

    if updated:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            # Local-dev settings.yaml is intentionally cleartext; not a production secret store.
            f.write(text)  # codeql[py/clear-text-storage-sensitive-data]

    return updated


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
    replacements: list[tuple[str, str]] = []

    forms_service = settings.get("forms_service") or {}
    links = forms_service.get("links") or {}
    if is_placeholder(links.get("signature_secret")):
        secret = secrets.token_urlsafe(32)
        replacements.append(("signature_secret: change-me", f"signature_secret: {secret}"))

    if not replacements:
        return

    if replace_settings_text(replacements):
        print("✅ Generated local secrets in `settings.yaml`:")
        for old, _ in replacements:
            key = old.split(":", 1)[0].strip()
            print(f"  - {key}")


def print_accounts_key_requirements() -> None:
    """List the permissions needed by the enabled integrations of each process."""
    settings = get_settings()
    for service, scopes in PROCESS_SCOPES.items():
        configured = settings.get(service)
        if configured is None or not needs_user_secret((configured.get("accounts") or {}).get("api_key")):
            continue
        enabled_scopes = []
        for scope in scopes:
            target = "sport" if scope == "accounts/issue-sport-token" else scope.partition("/")[0].replace("-", "_")
            integration = configured.get(f"{target}_integration", {})
            if integration.get("enabled", True):
                enabled_scopes.append(scope)
        if enabled_scopes:
            print(f"Configure {service}.accounts.api_key; outgoing scopes: {', '.join(enabled_scopes)}")
    print("Development: POST /api-keys/me in Accounts Swagger, using your own session (up to one month).")
    print("Production: an administrator issues a separate POST /api-keys key per service; never share credentials.")


def warn_remaining_placeholders() -> None:
    settings = get_settings()
    paths = list(iter_placeholder_paths(settings))
    if not paths:
        return

    print("⚠️ Replace remaining `change-me` placeholders before using these settings:")
    for path in paths:
        print(f"  - {path}")


def prepare() -> None:
    ensure_settings_file()
    fill_auto_generated_secrets()
    print_accounts_key_requirements()
    warn_remaining_placeholders()


if __name__ == "__main__":
    prepare()
