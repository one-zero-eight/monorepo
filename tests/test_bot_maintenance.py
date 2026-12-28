import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import ForwardMessage

from scripts import prepare
from scripts.printers import mailing_list, send_one_message
from tests.conftest_runtime_settings import MUSIC_ROOM_BOT_TOKEN


def test_prepare_scopes_secrets_and_keeps_comments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "settings.yaml"
    path.write_text(prepare.SETTINGS_TEMPLATE.read_text())
    monkeypatch.setattr(prepare, "SETTINGS_FILE", path)
    monkeypatch.setattr(prepare.getpass, "getpass", lambda _: MUSIC_ROOM_BOT_TOKEN)
    original = prepare.get_settings()
    prepare.fill_auto_generated_secrets()
    prepare.configure_bot("music_room")
    settings = yaml.safe_load(path.read_text())
    assert settings["music_room_bot_service"]["bot_token"] == MUSIC_ROOM_BOT_TOKEN
    assert (
        settings["forms_service"]["links"]["signature_secret"] != original["forms_service"]["links"]["signature_secret"]
    )
    for section in (
        "music_room_service",
        "printers_service",
        "printers_bot_service",
        "clubs_service",
        "room_booking_service",
    ):
        assert settings[section] == original[section]
    assert "# get it from @BotFather" in path.read_text()
    prepare.fill_auto_generated_secrets()
    prepare.configure_bot("music_room")
    assert prepare.get_settings() == settings


@pytest.mark.asyncio
async def test_forward_preview_resume_and_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    recipients = tmp_path / "ids"
    sent = tmp_path / "sent"
    recipients.write_text("1\n2\n2\n3\n")
    sent.write_text("1\n")
    args = [
        "forward",
        "--message-id",
        "42",
        "--mailing-list-path",
        str(recipients),
        "--already-sent-path",
        str(sent),
        "--delay",
        "0.001",
    ]
    monkeypatch.setattr(sys, "argv", args)
    forward = AsyncMock()
    monkeypatch.setattr(Bot, "forward_message", forward)
    await mailing_list.main()
    forward.assert_not_awaited()
    assert sent.read_text() == "1\n"
    method = ForwardMessage(chat_id=2, from_chat_id="@example", message_id=42)
    forward.side_effect = [
        TelegramRetryAfter(method, "retry", 0),
        None,
        TelegramForbiddenError(method, "blocked"),
        None,
    ]
    monkeypatch.setattr(sys, "argv", [*args, "--execute"])
    with pytest.raises(SystemExit, match="Failed deliveries: 1"):
        await mailing_list.main()
    assert sent.read_text() == "1\n2\n"
    await mailing_list.main()
    assert sent.read_text() == "1\n2\n3\n"
    assert [call.kwargs["chat_id"] for call in forward.await_args_list] == [2, 2, 3, 3]


@pytest.mark.asyncio
async def test_single_message_requires_execute(monkeypatch: pytest.MonkeyPatch):
    send = AsyncMock()
    monkeypatch.setattr(Bot, "send_message", send)
    args = ["send", "--chat-id", "42", "--message-text", "test"]
    monkeypatch.setattr(sys, "argv", args)
    await send_one_message.main()
    send.assert_not_awaited()
    monkeypatch.setattr(sys, "argv", [*args, "--execute"])
    await send_one_message.main()
    send.assert_awaited_once_with("42", "test")
