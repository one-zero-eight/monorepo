from src.config import root_settings
from src.config_root_schema import require_not_none
from src.maps.config_schema import MapsSettings

settings: MapsSettings = require_not_none(
    root_settings.maps_service,
    "Maps service settings are not configured, please check your settings file",
)
