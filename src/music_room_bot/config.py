from src.config import root_settings
from src.config_root_schema import require_not_none
from src.music_room_bot.config_schema import MusicRoomBotSettings

settings: MusicRoomBotSettings = require_not_none(
    root_settings.music_room_bot_service,
    "Music Room bot settings are not configured, please check your settings file",
)
