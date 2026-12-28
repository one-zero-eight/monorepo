from src.config import root_settings
from src.config_root_schema import require_not_none
from src.tabletennis.config_schema import TabletennisSettings

settings: TabletennisSettings = require_not_none(
    root_settings.tabletennis_service,
    "Tabletennis service settings are not configured, please check your settings file",
)
