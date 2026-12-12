from src.config import root_settings
from src.config_root_schema import require_not_none
from src.room_booking.config_schema import RoomBookingSettings

settings: RoomBookingSettings = require_not_none(
    root_settings.room_booking_service,
    "Room booking settings are not configured, please check your settings file",
)
