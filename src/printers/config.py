from src.config_root_schema import load_root_settings, require_not_none
from src.printers.config_schema import PrintersSettings

root_settings = load_root_settings()
environment = root_settings.environment
settings: PrintersSettings = require_not_none(
    root_settings.printers_service,
    "Printers settings are not configured, please check your settings file",
)
