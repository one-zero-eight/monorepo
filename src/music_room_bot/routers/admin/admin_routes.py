from typing import Any

from aiogram import Bot, types
from aiogram.filters import Command, Filter
from aiogram.fsm.state import any_state
from aiogram.types import BotCommandScopeChat, BufferedInputFile, TelegramObject, User
from aiogram.utils.i18n import gettext as _
from aiogram_dialog import Dialog, DialogManager, StartMode, Window
from aiogram_dialog.widgets.input import ManagedTextInput, TextInput
from aiogram_dialog.widgets.kbd import Cancel, Group, Select
from aiogram_dialog.widgets.text import Const, Format

from src.clients.music_room import UserStatus
from src.common_aiogram import callback_message, event_user
from src.music_room_bot.api_client import MusicRoomApi
from src.music_room_bot.constants import admin_commands, bot_commands
from src.music_room_bot.i18n import I18NFormat
from src.music_room_bot.routers.admin import router
from src.music_room_bot.routers.admin.states import ChangeStatusStates


class StatusFilter(Filter):
    _status: list[UserStatus] | None

    def __init__(self, status: list[UserStatus] | None = None):
        self._status = status

    async def __call__(
        self, event: TelegramObject, event_from_user: User, api_client: MusicRoomApi
    ) -> bool | dict[str, Any]:
        telegram_id = event_from_user.id
        user = await api_client.get_me(telegram_id=telegram_id)
        if user is None:
            return False
        if self._status is None:
            return {"status": user.status}

        return user.status in self._status


@router.message(Command("admin"), StatusFilter([UserStatus.LORD, UserStatus.ADMIN]))
async def enable_admin_mode(message: types.Message, bot: Bot):
    text = _("You are the Lord of the Music Room! You can use the following commands:")

    for command in admin_commands:
        text += f"\n{command.command} - {command.description}"

    await message.answer(text)
    await bot.set_my_commands(
        bot_commands + admin_commands,
        scope=BotCommandScopeChat(chat_id=event_user(message).id),
    )


@router.message(Command("export_users"), StatusFilter([UserStatus.LORD, UserStatus.ADMIN]))
async def export_users(message: types.Message, api_client: MusicRoomApi):
    response = await api_client.export_users(event_user(message).id)
    if response:
        bytes_, filename = response
        document = BufferedInputFile(bytes_, filename)
        await message.answer_document(document, caption=_("Here is the list of users."))
    else:
        await message.answer(_("Failed to export users."))


@router.message(any_state, Command("change_status"), StatusFilter([UserStatus.ADMIN]))
async def change_status(message: types.Message, dialog_manager: DialogManager):
    await dialog_manager.start(
        ChangeStatusStates.input_username,
        mode=StartMode.RESET_STACK,
        data={"requester_tg_id": event_user(message).id},
    )


async def on_username_input(
    message: types.Message, _widget: ManagedTextInput[str], dialog_manager: DialogManager, username: str
):
    api_client: MusicRoomApi = dialog_manager.middleware_data["api_client"]
    username = username.lstrip("@")
    user = await api_client.get_user(event_user(message).id, alias=username)
    if not user:
        await message.answer(_("User not found. Please try again"))
        return

    dialog_manager.dialog_data["username"] = username
    dialog_manager.dialog_data["user_tg_id"] = user.telegram_id
    dialog_manager.dialog_data["current_status"] = user.status

    await dialog_manager.next()


async def on_status_selected(
    callback: types.CallbackQuery, _widget: Select, dialog_manager: DialogManager, new_status: str
):
    api_client: MusicRoomApi = dialog_manager.middleware_data["api_client"]
    user_tg_id = dialog_manager.dialog_data["user_tg_id"]

    success = await api_client.set_user_status(
        requester_tg_id=callback.from_user.id,
        telegram_id=user_tg_id,
        status=UserStatus(new_status),
    )

    if success:
        await callback_message(callback).answer(
            _("✅ Successfully updated status for @{username}").format(username=dialog_manager.dialog_data["username"])
        )
    else:
        await callback_message(callback).answer(_("❌ Failed to update user status"))

    await dialog_manager.done()


async def get_dialog_data(dialog_manager, **kwargs):
    return dialog_manager.dialog_data


CUSTOM_STATUSES = [status for status in UserStatus if status != UserStatus.FREE]


async def get_users_with_status(dialog_manager: DialogManager, event_from_user: User, **_kwargs):
    api_client: MusicRoomApi = dialog_manager.middleware_data["api_client"]
    users = await api_client.get_all_users(event_from_user.id)

    grouped: dict[UserStatus, list[str]] = {}
    for user in users:
        if user.status == UserStatus.FREE:
            continue
        label = f"@{user.alias}" if user.alias else (user.name or f"id:{user.telegram_id}")
        grouped.setdefault(user.status, []).append(label)

    lines: list[str] = []
    for status in CUSTOM_STATUSES:
        members = grouped.get(status)
        if not members:
            continue
        lines.append(f"[{status.value}]")
        lines.extend(f"   {member}" for member in sorted(members, key=str.lower))

    return {"users_list": "\n".join(lines) if lines else "—"}


username_window = Window(
    I18NFormat(
        "List of current users with a custom status:\n{users_list}\n\n"
        "Please enter the username of the user whose status you want to change:"
    ),
    TextInput(id="username", on_success=on_username_input),
    Cancel(Const("❌")),
    state=ChangeStatusStates.input_username,
    getter=get_users_with_status,
)

status_window = Window(
    I18NFormat("Select new status for @{username}\nCurrent status: {current_status}"),
    Group(
        Select(
            items=[(status.value, status.value) for status in UserStatus],
            id="status_selector",
            item_id_getter=lambda x: x[0],
            text=Format("{item[0]}"),
            on_click=on_status_selected,
        ),
        width=2,
    ),
    Cancel(Const("❌")),
    state=ChangeStatusStates.select_status,
    getter=get_dialog_data,
)

change_status_dialog = Dialog(username_window, status_window)

router.include_router(change_status_dialog)
