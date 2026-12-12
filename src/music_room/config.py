from src.config import root_settings
from src.config_root_schema import require_not_none
from src.music_room.config_schema import MusicRoomServiceSettings

settings: MusicRoomServiceSettings = require_not_none(
    root_settings.music_room_service,
    "Music Room settings are not configured, please check your settings file",
)
