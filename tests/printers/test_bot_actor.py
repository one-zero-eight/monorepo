"""Keep print and scan jobs separate for users in the same chat."""

import asyncio
import datetime as dtm
import io
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.base import BaseSession
from aiogram.filters import Command
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import TelegramMethod
from aiogram.types import CallbackQuery, Chat, Document, File, Message, Update, User

from src.auth.service_to_service import ServiceToServiceAuth
from src.clients.printers import PrintingOptions, ScanningOptions
from src.common_aiogram import user_api_middleware
from src.common_config import ServiceToServiceSettings
from src.printers_bot.api_client import PrintersApi
from src.printers_bot.entry_filters import CallbackFromConfirmationMessageFilter
from src.printers_bot.fsm_context import PrinterFSMContext, PrinterFSMContextMiddleware
from src.printers_bot.routers import tools
from src.printers_bot.routers.printing import printing
from src.printers_bot.routers.printing.print_settings import printer_setup
from src.printers_bot.routers.printing.printing_states import PrintWork
from src.printers_bot.routers.printing.printing_tools import MenuCallback
from src.printers_bot.routers.scanning import scanning
from src.printers_bot.routers.scanning.scan_settings import name_setup, scanner_setup
from src.printers_bot.routers.scanning.scanning_states import ScanWork
from src.printers_bot.routers.scanning.scanning_tools import ScanConfigureCallback, ScanningPausedCallback
from tests.conftest_runtime_settings import PRINTERS_BOT_TOKEN
from tests.gateway_boundary import gateway_transport

SCANS = Path(__file__).parent / "fixtures/synthetic_scans.pdf"
BOT_USER = User(id=987654321, is_bot=True, first_name="Fake Printer Bot")


def message(message_id: int, chat_id: int, *, user_id: int | None = None, text: str | None = None) -> Message:
    return Message(
        message_id=message_id,
        date=dtm.datetime.now(dtm.UTC),
        chat=Chat(id=chat_id, type="supergroup" if chat_id < 0 else "private"),
        from_user=BOT_USER if user_id is None else User(id=user_id, is_bot=False, first_name="Test"),
        text=text,
        caption="Prepared work",
        document=Document(file_id="input", file_unique_id="unique", file_name="input.pdf", file_size=100),
    )


def callback(update_id: int, actor: int, chat_id: int, message_id: int, data: str) -> Update:
    return Update(
        update_id=update_id,
        callback_query=CallbackQuery(
            id=str(update_id),
            from_user=User(id=actor, is_bot=False, first_name="Test"),
            chat_instance="test-group",
            message=message(message_id, chat_id),
            data=data,
        ),
    )


class TelegramBoundary(BaseSession):
    def __init__(self, pdf: bytes):
        super().__init__()
        self.pdf = pdf
        self.calls: list[TelegramMethod[Any]] = []
        self.next_message_id = 500
        self.markup_updated = asyncio.Event()

    async def close(self) -> None:
        pass

    async def make_request(self, bot: Bot, method: TelegramMethod[Any], timeout: int | None = None) -> Any:
        self.calls.append(method)
        name = method.__api_method__
        if name == "getFile":
            return File(file_id="input", file_unique_id="unique", file_size=len(self.pdf), file_path="input.pdf")
        if name == "getMe":
            return BOT_USER
        if name in {"answerCallbackQuery", "deleteMessage", "sendChatAction"}:
            return True
        if name == "editMessageReplyMarkup":
            self.markup_updated.set()
        chat_id = getattr(method, "chat_id", None)
        assert isinstance(chat_id, int), name
        message_id = getattr(method, "message_id", None)
        if message_id is None:
            self.next_message_id += 1
            message_id = self.next_message_id
        return message(message_id, chat_id, text=getattr(method, "text", None)).as_(bot)

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes]:
        yield self.pdf


@asynccontextmanager
async def flow(app, monkeypatch, users, make_internal_token, printers_bot_accounts):
    auth = ServiceToServiceAuth(
        printers_bot_accounts, ServiceToServiceSettings(api_url="https://api.innohassle.ru"), audience="printers"
    )
    captured = []

    async def capture(request):
        captured.append(request)

    original_tasks = set(tools.expiration_tasks)
    session = TelegramBoundary(SCANS.read_bytes())
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.update.outer_middleware(user_api_middleware)
    dispatcher.message.outer_middleware(PrinterFSMContextMiddleware())
    dispatcher.callback_query.outer_middleware(PrinterFSMContextMiddleware())
    router = Router()
    router.message.register(scanning.command_scan_handler, Command("scan"))
    router.message.register(name_setup.apply_settings_name, ScanWork.setup_name, F.text)
    router.message.register(printing.document_handler, F.document)
    router.callback_query.register(
        printing.start_print_handler, CallbackFromConfirmationMessageFilter(), MenuCallback.filter(F.menu == "confirm")
    )
    router.callback_query.register(
        scanning.send_new_started_scan_confirmation_message_handler,
        CallbackFromConfirmationMessageFilter(),
        ScanningPausedCallback.filter(F.menu == "scan-new"),
    )
    router.callback_query.register(
        scanning.scanning_paused_remove_last_handler,
        CallbackFromConfirmationMessageFilter(),
        ScanningPausedCallback.filter(F.menu == "remove-last"),
    )
    router.callback_query.register(
        scanning.scanning_paused_finish_handler,
        CallbackFromConfirmationMessageFilter(),
        ScanningPausedCallback.filter(F.menu == "finish"),
    )
    router.callback_query.register(printer_setup.job_settings_printer, MenuCallback.filter(F.menu == "printer"))
    router.callback_query.register(
        scanner_setup.scan_options_scanner, ScanConfigureCallback.filter(F.menu == "scanner")
    )
    dispatcher.include_router(router)
    async with (
        Bot(PRINTERS_BOT_TOKEN, session=session) as bot,
        httpx.AsyncClient(
            auth=auth,
            transport=gateway_transport(
                app, "printers", {"inh_svc_printers-bot-test-only": "printers/bot"}, users, make_internal_token
            ),
            event_hooks={"request": [capture]},
        ) as http,
    ):
        dispatcher["api_client"] = PrintersApi(http, auth.api_url)
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as equipment:
            equipment.head("http://printer.test:631").respond(405)
            equipment.get("http://printer.test:631").respond(200, text="<html></html>")
            equipment.head("https://scanner.test/eSCL/ScannerStatus").respond(200)
            equipment.post("https://scanner.test/eSCL/ScanJobs").respond(
                201, headers={"Location": "/eSCL/ScanJobs/urn:uuid:actor-flow"}
            )
            equipment.get("https://scanner.test/eSCL/ScanJobs/urn:uuid:actor-flow/NextDocument").respond(
                200, content=session.pdf
            )
            equipment.delete("https://scanner.test/eSCL/ScanJobs/urn:uuid:actor-flow").respond(200)
            try:
                yield dispatcher, bot, session, captured
            finally:
                tasks = set(tools.expiration_tasks) - original_tasks
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await dispatcher.storage.close()


@pytest.fixture
def bot_flow(printers_client, monkeypatch, inh_accounts_mock_users, make_internal_token, printers_bot_accounts):
    return lambda: flow(
        printers_client.app, monkeypatch, inh_accounts_mock_users, make_internal_token, printers_bot_accounts
    )


def context(dispatcher, bot, chat_id, actor):
    return PrinterFSMContext(dispatcher.fsm.get_context(bot, chat_id=chat_id, user_id=actor))


@pytest.mark.parametrize("group", [False, True])
def test_real_dispatcher_upload_and_print_callbacks_keep_two_users_separate(
    printers_client, bot_flow, cups_server, monkeypatch, group
):
    original_attributes = cups_server.getJobAttributes.return_value
    cups_server.printFile.side_effect = [41, 42]
    cups_server.getJobAttributes.return_value = {"job-state": 9, "job-state-reasons": "job-completed-successfully"}

    async def scenario():
        async with bot_flow() as (dispatcher, bot, telegram, captured):
            actors = (3001, 3002)
            chats = {actor: -1009000 if group else actor for actor in actors}
            for actor in actors:
                await context(dispatcher, bot, chats[actor], actor).set_data({"printer": "test-printer"})
            await asyncio.gather(
                *(
                    dispatcher.feed_update(
                        bot, Update(update_id=actor, message=message(actor, chats[actor], user_id=actor))
                    )
                    for actor in actors
                )
            )
            filenames = []
            for actor in actors:
                state = context(dispatcher, bot, chats[actor], actor)
                data = await state.get_data()
                assert await state.get_state() == PrintWork.settings_menu.state
                filenames.append(data["filename"])
                await dispatcher.feed_update(
                    bot,
                    callback(
                        actor + 10,
                        actor,
                        chats[actor],
                        data["confirmation_message_id"],
                        MenuCallback(menu="confirm").pack(),
                    ),
                )
                assert await state.get_state() is None
            assert filenames[0] != filenames[1]
            uploaded = [r for r in captured if r.url.path == "/print/prepare"]
            assert {r.headers["X-Telegram-User-Id"] for r in uploaded} == {"3001", "3002"}
            printed = [r for r in captured if r.url.path == "/print/print"]
            assert [(r.headers["X-Telegram-User-Id"], r.url.params["filename"]) for r in printed] == list(
                zip(map(str, actors), filenames, strict=True)
            )
            assert all(r.headers["X-Telegram-User-Id"] in {"3001", "3002"} for r in captured)
            assert cups_server.printFile.call_count == 2
            delivery_chats = {getattr(method, "chat_id", None) for method in telegram.calls} - {None}
            assert delivery_chats == set(chats.values())

    try:
        printers_client.portal.call(scenario)
    finally:
        cups_server.printFile.side_effect = None
        cups_server.getJobAttributes.return_value = original_attributes


def test_real_dispatcher_bot_authored_new_scan_continuation_remove_finish_and_foreign_callback(
    printers_client, bot_flow, monkeypatch
):
    async def scenario():
        async with bot_flow() as (dispatcher, bot, telegram, captured):
            chat_id = -1009000
            state = context(dispatcher, bot, chat_id, 3001)
            await state.set_state(ScanWork.pause_menu)
            await state.set_data(
                {
                    "confirmation_message_id": 401,
                    "scanner": "test-scanner",
                    "mode": "manual",
                    "scan_sides": "false",
                    "crop": "false",
                    "quality": "300",
                    "scan_result_pages_count": 5,
                }
            )
            await dispatcher.feed_update(
                bot, callback(1, 3001, chat_id, 401, ScanningPausedCallback(menu="scan-new").pack())
            )
            data = await state.get_data()
            assert await state.get_state() == ScanWork.pause_menu.state
            assert data["confirmation_message_id"] != 401
            assert data["scan_result_pages_count"] == 5
            assert data["scan_server_name"] is not None
            previous_count = len(captured)
            await dispatcher.feed_update(
                bot,
                callback(
                    2, 3002, chat_id, data["confirmation_message_id"], ScanningPausedCallback(menu="remove-last").pack()
                ),
            )
            assert len(captured) == previous_count
            await dispatcher.feed_update(
                bot,
                callback(
                    3, 3001, chat_id, data["confirmation_message_id"], ScanningPausedCallback(menu="remove-last").pack()
                ),
            )
            updated = await state.get_data()
            assert updated["scan_result_pages_count"] == 4
            assert updated["scan_server_name"] != data["scan_server_name"]
            await state.set_state(ScanWork.setup_name)
            await dispatcher.feed_update(
                bot,
                Update(update_id=30, message=message(402, chat_id, user_id=3001, text="Own renamed scan")),
            )
            assert (await state.get_data())["scan_name"] == "Own renamed scan.pdf"
            assert await state.get_state() == ScanWork.pause_menu.state
            await dispatcher.feed_update(
                bot,
                callback(
                    4, 3001, chat_id, data["confirmation_message_id"], ScanningPausedCallback(menu="finish").pack()
                ),
            )
            assert await state.get_state() is None
            assert all(r.headers["X-Telegram-User-Id"] == "3001" for r in captured)
            assert {r.url.path for r in captured} >= {
                "/scan/manual/start_scan",
                "/scan/manual/wait_and_merge",
                "/scan/manual/cancel_scan",
                "/scan/get_file",
                "/scan/manual/remove_last_page",
                "/scan/manual/delete_file",
            }
            assert all(getattr(method, "chat_id", chat_id) == chat_id for method in telegram.calls)

    printers_client.portal.call(scenario)


@pytest.mark.parametrize("equipment", ["printer", "scanner"])
def test_group_command_interrupts_only_own_print_or_scan_work(
    printers_client, bot_flow, cups_server, monkeypatch, equipment
):
    async def scenario():
        async with bot_flow() as (dispatcher, bot, telegram, captured):
            api = dispatcher["api_client"].for_user(3001)
            chat_id = -1009000
            owner = context(dispatcher, bot, chat_id, 3001)
            foreign = context(dispatcher, bot, chat_id, 3002)
            await owner.set_data(
                {
                    "confirmation_message_id": 401,
                    "printer": "test-printer",
                    "pages": 5,
                    "copies": "1",
                    "page_ranges": None,
                    "sides": "one-sided",
                    "number_up": "1",
                    "scanner": "test-scanner",
                    "mode": "manual",
                    "quality": "300",
                    "crop": "false",
                    "scan_sides": "false",
                    "scan_result_pages_count": 5,
                }
            )
            if equipment == "printer":
                prepared = await api.prepare_document("input.pdf", io.BytesIO(telegram.pdf))
                job = await api.begin_job(prepared.filename, "test-printer", PrintingOptions())
                await owner.update_data(job_id=job)
                await owner.set_state(PrintWork.printing)
                cancel_path = "/print/cancel"
            else:
                scanner = await api.get_scanner("test-scanner")
                assert scanner is not None
                job = await api.start_manual_scan(scanner, ScanningOptions(crop="false"))
                await owner.update_data(scan_job_id=job)
                await owner.set_state(ScanWork.pause_menu)
                cancel_path = "/scan/manual/cancel_scan"
            captured.clear()
            await foreign.set_data({"scanner": "test-scanner", "mode": "manual"})
            await dispatcher.feed_update(
                bot, Update(update_id=1, message=message(403, chat_id, user_id=3002, text="/scan"))
            )
            assert not any(request.url.path == cancel_path for request in captured)
            cups_server.cancelJob.assert_not_called()
            captured.clear()
            await dispatcher.feed_update(
                bot, Update(update_id=2, message=message(404, chat_id, user_id=3001, text="/scan"))
            )
            cancelled = [request for request in captured if request.url.path == cancel_path]
            assert len(cancelled) == 1
            assert cancelled[0].headers["X-Telegram-User-Id"] == "3001"
            assert await owner.get_state() == ScanWork.settings_menu.state
            assert all(getattr(method, "chat_id", chat_id) == chat_id for method in telegram.calls)

    printers_client.portal.call(scenario)


@pytest.mark.parametrize("equipment", ["printer", "scanner"])
def test_status_background_continuation_uses_update_sender_not_bot_reply_sender_or_chat(
    printers_client, bot_flow, monkeypatch, equipment
):
    async def scenario():
        async with bot_flow() as (dispatcher, bot, telegram, captured):
            state = context(dispatcher, bot, -1009000, 3001)
            if equipment == "printer":
                await state.set_state(PrintWork.settings_menu)
                packed = MenuCallback(menu="printer").pack()
            else:
                await state.set_state(ScanWork.settings_menu)
                packed = ScanConfigureCallback(menu="scanner").pack()
            await dispatcher.feed_update(bot, callback(1, 3001, -1009000, 401, packed))
            await asyncio.wait_for(telegram.markup_updated.wait(), timeout=3)
            assert len(captured) == 2  # catalog plus asynchronous status update
            assert all(request.headers["X-Telegram-User-Id"] == "3001" for request in captured)
            assert any(method.__api_method__ == "editMessageReplyMarkup" for method in telegram.calls)

    printers_client.portal.call(scenario)
