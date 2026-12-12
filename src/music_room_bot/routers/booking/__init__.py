from aiogram import Router

router = Router(name="booking")

import src.music_room_bot.routers.booking.create_booking_routes  # noqa
import src.music_room_bot.routers.booking.my_bookings_routes  # noqa
