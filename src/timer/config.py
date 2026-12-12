from src.config import root_settings
from src.config_root_schema import require_not_none
from src.timer.config_schema import TimerSettings

settings: TimerSettings = require_not_none(
    root_settings.timer_service,
    "Timer settings are not configured, please check your settings file",
)
