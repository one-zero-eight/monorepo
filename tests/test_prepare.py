"""Preparation never issues credentials, prompts for a shared key, or leaks secret values."""

import webbrowser

import pytest
import yaml

from scripts import prepare


def test_prepare_generates_only_local_form_secret(tmp_path, monkeypatch, capsys):
    path = tmp_path / "settings.yaml"
    original = {
        "environment": "development",
        "clubs_service": {"accounts": {"api_key": "already-configured"}},
        "forms_service": {"links": {"signature_secret": "change-me"}},
        "metrics": {"api_key": "unchanged-metrics"},
    }
    path.write_text(yaml.safe_dump(original))
    monkeypatch.setattr(prepare, "SETTINGS_FILE", path)
    prepare.fill_auto_generated_secrets()
    result = yaml.safe_load(path.read_text())
    secret = result["forms_service"]["links"]["signature_secret"]
    assert secret != original["forms_service"]["links"]["signature_secret"]
    assert secret not in capsys.readouterr().out
    result["forms_service"] = original["forms_service"]
    assert result == original


@pytest.mark.parametrize(
    "process, expected",
    [
        (
            "schedule_service",
            {
                "accounts/issue-sport-token",
                "schedule-assistant/s2s",
                "room-booking/s2s",
                "events/s2s",
                "music-room/s2s",
            },
        ),
        ("schedule_assistant_service", {"room-booking/s2s"}),
        ("room_booking_service", {"accounts/read-users"}),
        ("events_service", {"accounts/read-users", "clubs/s2s"}),
        ("when2meet_service", {"accounts/read-users", "room-booking/book-for-user"}),
        ("music_room_service", {"music-room-bot/s2s"}),
        ("music_room_bot_service", {"music-room/bot", "music-room/s2s"}),
        ("printers_bot_service", {"printers/bot"}),
        ("clubs_service", {"accounts/read-users"}),
        ("board_games_service", {"accounts/read-users"}),
        ("tabletennis_service", {"accounts/read-users"}),
    ],
)
def test_process_scopes_are_minimal_and_not_a_shared_union(process, expected):
    assert set(prepare.PROCESS_SCOPES[process]) == expected


def test_self_profile_services_need_no_accounts_lookup_grant():
    assert not {"printers_service", "maps_service", "forms_service", "student_affairs_service"}.intersection(
        prepare.PROCESS_SCOPES
    )


def test_key_instructions_do_not_open_browser_or_overwrite_settings(tmp_path, monkeypatch, capsys):
    path = tmp_path / "settings.yaml"
    original = "environment: development\nmusic_room_bot_service: {}\nprinters_bot_service: {accounts: {api_key: keep-secret}}\n"
    path.write_text(original)
    monkeypatch.setattr(prepare, "SETTINGS_FILE", path)
    monkeypatch.setattr(webbrowser, "open", lambda *_: pytest.fail("must not open an issuance URL"))
    prepare.print_accounts_key_requirements()
    output = capsys.readouterr().out
    assert "music_room_bot_service.accounts.api_key" in output
    assert "printers_bot_service.accounts.api_key" not in output
    assert "keep-secret" not in output
    assert "POST /api-keys/me" in output
    assert path.read_text() == original


def test_key_instructions_skip_disabled_integrations(monkeypatch, capsys):
    settings = {
        "schedule_service": {
            "music_room_integration": {"enabled": False},
            "room_booking_integration": {"enabled": False},
            "events_integration": {},
        },
        "when2meet_service": {"room_booking_integration": {"enabled": False}},
    }
    monkeypatch.setattr(prepare, "get_settings", lambda: settings)
    prepare.print_accounts_key_requirements()
    output = capsys.readouterr().out
    assert "room-booking/book-for-user" not in output
    assert "room-booking/s2s" not in output and "music-room/s2s" not in output
    assert "events/s2s" in output and "schedule-assistant/s2s" in output
    assert "accounts/read-users" in output and "accounts/issue-sport-token" in output


def test_example_requests_keys_only_for_enabled_integrations(monkeypatch, capsys):
    monkeypatch.setattr(prepare, "SETTINGS_FILE", prepare.SETTINGS_TEMPLATE)
    prepare.print_accounts_key_requirements()
    output = capsys.readouterr().out
    assert "schedule_service.accounts.api_key" not in output
    assert "schedule_assistant_service.accounts.api_key" not in output
    assert "music_room_service.accounts.api_key" not in output
    assert "accounts/issue-sport-token" not in output
    assert "clubs/s2s" in output and "music-room/bot" in output and "printers/bot" in output
