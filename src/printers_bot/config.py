from src.config_root_schema import load_root_settings, require_not_none
from src.printers_bot.config_schema import PrintersBotSettings

root_settings = load_root_settings()
environment = root_settings.environment
settings: PrintersBotSettings = require_not_none(
    root_settings.printers_bot_service,
    "Printers bot settings are not configured, please check your settings file",
)
