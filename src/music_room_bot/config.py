from src.config_root_schema import load_root_settings, require_not_none
from src.music_room_bot.config_schema import MusicRoomBotSettings

root_settings = load_root_settings()
environment = root_settings.environment
settings: MusicRoomBotSettings = require_not_none(
    root_settings.music_room_bot_service,
    "Music Room bot settings are not configured, please check your settings file",
)
