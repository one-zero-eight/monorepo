from aiogram import Router

router = Router(name="admin")

import src.music_room_bot.routers.admin.admin_routes  # noqa
