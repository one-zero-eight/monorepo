"""Manage Music Room profiles, access levels, and booking allowances."""

__all__ = ["router"]

import datetime as dtm
import io
from typing import Annotated, cast

import docx
from docx.shared import Emu
from fastapi import APIRouter, Query, Response
from fastapi.responses import JSONResponse
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from sqlalchemy.exc import NoResultFound

from src.common_datetime import moscow_now, moscow_today
from src.music_room.dependencies import UserRepoDep, VerifiedDep, VerifiedUserDep
from src.music_room.exceptions import ForbiddenException
from src.music_room.modules.auth.schemas import VerificationSource
from src.music_room.modules.users.schemas import FillUserProfile, SyncTelegramAliasRequest, UserStatus, ViewUser

router = APIRouter(tags=["Users"], route_class=AutoDeriveResponsesAPIRoute)


DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get(
    "/users/export",
    responses={200: {"content": {DOCX_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}}}},
    response_class=Response,
)
async def get_list_of_all_users(user_repo: UserRepoDep, verified: VerifiedDep, as_bot: bool = False):
    if as_bot:
        if verified.source != VerificationSource.BOT:
            raise ForbiddenException()
    else:
        if verified.user_id is None:
            raise ForbiddenException()
        issuer = await user_repo.get_user(verified.user_id)
        if issuer is None or issuer.status not in (UserStatus.LORD, UserStatus.ADMIN):
            raise ForbiddenException()

    users = await user_repo.get_all_users()
    users = [user for user in users if user.status != UserStatus.BANNED and user.is_using_music_room]
    users.sort(key=lambda x: x.name or "")

    document = docx.Document()
    document.add_heading("Список музыкальной комнаты", 0)

    table = document.add_table(rows=1, cols=3, style="TableGrid")

    hdr_cells = table.rows[0].cells
    hdr_cells[0].text = "№"
    hdr_cells[1].text = "Фамилия Имя"
    hdr_cells[2].text = "Telegram"

    # set bold for header
    for cell in table.rows[0].cells:
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True

    for i, user in enumerate(users, 1):
        row_cells = table.add_row().cells
        row_cells[0].text = str(i)
        row_cells[1].text = user.name or "неизвестно"
        row_cells[2].text = f"@{user.alias}"

    # set width for columns
    for cell in table.columns[0].cells:
        cell.width = Emu(500000)

    document.add_page_break()

    bytes_stream = io.BytesIO()
    document.save(bytes_stream)
    bytes_ = bytes_stream.getvalue()

    bytes_stream.close()
    date = moscow_now().strftime("%d.%m.%Y")
    headers = {
        "Content-Disposition": f"attachment; filename={date}.docx",
    }
    return Response(
        content=bytes_,
        headers=headers,
        media_type=DOCX_MEDIA_TYPE,
    )


@router.get("/users/")
async def get_all_users(user_repo: UserRepoDep, verification: VerifiedDep) -> list[ViewUser]:
    if verification.source not in (VerificationSource.BOT, VerificationSource.API):
        raise ForbiddenException()
    return await user_repo.get_all_users()


@router.get("/users/me")
async def get_me(user_repo: UserRepoDep, verified: VerifiedUserDep) -> ViewUser:
    # A verified user_id always references an existing user
    return cast(ViewUser, await user_repo.get_user(verified.user_id))


@router.post("/users/me/fill_profile")
async def fill_profile(user_repo: UserRepoDep, user: FillUserProfile, verified: VerifiedUserDep) -> ViewUser:
    return await user_repo.fill_profile(verified.user_id, user)


@router.get("/users/me/remaining_weekly_hours")
async def get_remaining_weekly_hours(
    user_repo: UserRepoDep,
    verified: VerifiedDep,
    date: Annotated[
        dtm.date | None,
        Query(
            default_factory=moscow_today,
            description="Date for which to get remaining hours (iso format). Default: server-side today",
        ),
    ],
) -> float:
    if date is None:
        date = moscow_today()
    return await user_repo.remaining_weekly_hours(verified.user_id, date)


@router.get("/users/me/remaining_daily_hours")
async def get_remaining_daily_hours(
    user_repo: UserRepoDep,
    verified: VerifiedDep,
    date: Annotated[
        dtm.date | None,
        Query(
            default_factory=moscow_today,
            description="Date for which to get remaining hours (iso format). Default: server-side today",
        ),
    ],
) -> float:
    if date is None:
        date = moscow_today()
    return await user_repo.remaining_daily_hours(verified.user_id, date)


@router.get("/users/user_id")
async def get_user_id(
    user_repo: UserRepoDep,
    verification: VerifiedDep,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
) -> int | None:
    if verification.source not in (VerificationSource.BOT, VerificationSource.API):
        raise ForbiddenException()
    return await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)


@router.post("/users/sync_telegram_alias")
async def sync_telegram_alias(
    user_repo: UserRepoDep,
    data: SyncTelegramAliasRequest,
    verified: VerifiedDep,
) -> int | None:
    if verified.source != VerificationSource.BOT or verified.telegram_id is not None:
        raise ForbiddenException()

    return await user_repo.sync_telegram_alias(data.telegram_id, data.username)


@router.get("/users/get_user")
async def get_user(
    user_repo: UserRepoDep,
    verification: VerifiedDep,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
) -> ViewUser:
    if verification.source not in (VerificationSource.BOT, VerificationSource.API):
        raise ForbiddenException()

    user_id = await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)
    # An unknown user fails response validation (HTTP 500), as in the standalone service
    return cast(ViewUser, await user_repo.get_user(user_id=user_id))


@router.post("/users/set_status")
async def set_user_status(
    user_repo: UserRepoDep,
    verified: VerifiedDep,
    status: UserStatus,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
    as_bot: bool = False,
):
    if as_bot:
        if verified.source != VerificationSource.BOT:
            raise ForbiddenException()
    else:
        if verified.user_id is None:
            raise ForbiddenException()
        issuer = await user_repo.get_user(verified.user_id)
        if issuer is None or issuer.status != UserStatus.ADMIN:
            raise ForbiddenException()

    user_id = await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)
    try:
        await user_repo.set_status(user_id=user_id, status=status)
        return {"status": "success"}
    except NoResultFound:
        return JSONResponse(status_code=404, content={"status": "error, no such user"})


@router.post("/users/is_using_music_room")
async def set_is_using_music_room(
    user_repo: UserRepoDep,
    verification: VerifiedDep,
    is_using_music_room: bool,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
):
    if verification.source not in (VerificationSource.BOT, VerificationSource.API):
        raise ForbiddenException()

    user_id = await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)
    if user_id is None:
        return JSONResponse(status_code=404, content={"status": "error, no such user"})

    try:
        await user_repo.set_is_using_music_room(user_id=user_id, value=is_using_music_room)
        return {"status": "success"}
    except NoResultFound:
        return JSONResponse(status_code=404, content={"status": "error, no such user"})
