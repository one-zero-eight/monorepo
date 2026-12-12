from src.config_root_schema import load_root_settings, require_not_none
from src.music_room.config_schema import MusicRoomServiceSettings

root_settings = load_root_settings()
environment = root_settings.environment
settings: MusicRoomServiceSettings = require_not_none(
    root_settings.music_room_service,
    "Music Room settings are not configured, please check your settings file",
)
