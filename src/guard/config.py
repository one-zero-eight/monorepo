from src.config import root_settings
from src.config_root_schema import require_not_none
from src.guard.config_schema import GuardSettings

settings: GuardSettings = require_not_none(
    root_settings.guard_service,
    "Guard service settings are not configured, please check your settings file",
)
