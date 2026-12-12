from src.config import root_settings
from src.config_root_schema import require_not_none
from src.when2meet.config_schema import When2MeetSettings

settings: When2MeetSettings = require_not_none(
    root_settings.when2meet_service,
    "When2Meet settings are not configured, please check your settings file",
)
