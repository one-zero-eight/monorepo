from src.board_games.config_schema import BoardGamesSettings
from src.config import root_settings
from src.config_root_schema import require_not_none

settings: BoardGamesSettings = require_not_none(
    root_settings.board_games_service,
    "Board games service settings are not configured, please check your settings file",
)
