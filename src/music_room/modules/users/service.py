"""Export the Music Room user list as a Word document."""

import io

import docx
from docx.shared import Emu
from fastapi import Response

from src.common_datetime import moscow_now
from src.music_room.modules.users.repository import SqlUserRepository
from src.music_room.modules.users.schemas import UserStatus

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


async def export_users(user_repo: SqlUserRepository) -> Response:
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
        row_cells[2].text = f"@{user.alias}" if user.alias else ""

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
