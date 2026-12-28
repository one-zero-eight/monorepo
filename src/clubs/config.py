from src.clubs.config_schema import ClubsSettings
from src.config import root_settings
from src.config_root_schema import require_not_none

settings: ClubsSettings = require_not_none(
    root_settings.clubs_service,
    "Clubs service settings are not configured, please check your settings file",
)
