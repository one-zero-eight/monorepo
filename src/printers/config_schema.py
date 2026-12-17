from pathlib import Path

from pydantic import Field, SecretStr

from src.common_config import MongoDatabaseSettings, ServiceSettingsBase
from src.common_pydantic import BaseSchema


class Printer(BaseSchema):
    display_name: str
    "Display name of the printer, it will be shown to the user"
    cups_name: str
    "Name of the printer in CUPS"
    ipp: str = Field(examples=["192.168.1.1:631", "host.docker.internal:62102", "127.0.0.1:62102"])
    "IP address of the printer for accessing IPP. Always specify a port."


class Scanner(BaseSchema):
    display_name: str
    "Display name of the scanner, it will be shown to the user"
    name: str
    "Identifier of the scanner for the application"
    escl: str = Field(examples=["https://192.168.1.1:9096/eSCL", "https://host.docker.internal:50001/eSCL"])
    "ESCL base url"


class PrintersSettings(ServiceSettingsBase):
    mongo: MongoDatabaseSettings = Field(default_factory=MongoDatabaseSettings)
    "MongoDB database settings; the database from the URI is used, otherwise 'printers'"
    bot_token: SecretStr
    "Token of the Printers Telegram bot from @BotFather, used to verify requests from the bot"
    unoserver_server: str = "127.0.0.1"
    "unoserver server network"
    unoserver_port: int = 2003
    "Unoserver server network port"
    cups_server: str | None = Field(
        default=None,
        examples=["127.0.0.1", "cups"],
    )
    "CUPS hostname, if None then /run/cups-socket/cups.sock will be used"
    cups_port: int = 631
    "CUPS port"
    cups_user: str | None = None
    "CUPS username, if None then current user will be used"
    cups_password: SecretStr | None = None
    "CUPS password"
    printers_list: list[Printer] = Field(default_factory=list)
    "List of printers"
    scanners_list: list[Scanner] = Field(default_factory=list)
    "List of scanners"
    temp_dir: Path = Path("tmp/printers")
    "Directory for converted, prepared and scanned files; each API process uses its own subdirectory"
    auto_crop_model_path: Path = Path("models/printers/fastvit_sa24_h_e_bifpn_256_fp32.onnx")
    "DocAligner FastViT-SA24 ONNX model for scan auto-crop, see `scripts/printers/download_auto_crop_model.py`"
