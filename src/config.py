"""Load settings once for the current process, separately from schema generation."""

from src.config_root_schema import load_root_settings

root_settings = load_root_settings()
