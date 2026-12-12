"""Generate HTTP clients from local service routes, without running the applications."""

import argparse
import json
import os
import subprocess  # noqa: S404 — isolates service imports during local code generation
import sys
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from httpxgen.generator import GenerationError
from httpxgen.io import write_client
from httpxgen.openapi import OpenAPISpec

from scripts.export_openapi import SERVICES
from scripts.service_openapi import Service, verify_operation

ROOT = Path(__file__).absolute().parent.parent
CLIENTS = {
    "clubs": "ClubsClient",
    "events": "EventsClient",
    "room_booking": "RoomBookingClient",
    "schedule": "ScheduleClient",
    "schedule_assistant": "ScheduleAssistantClient",
    "maps": "MapsClient",
    "when2meet": "When2MeetClient",
    "music_room": "MusicRoomClient",
    "music_room_bot": "MusicRoomBotClient",
    "printers": "PrintersClient",
}


def load_schema(service: str) -> dict[str, Any]:
    if service not in SERVICES:
        raise ValueError(f"Unregistered local service: {service}")
    with TemporaryDirectory() as temporary:
        exported = Path(temporary) / "openapi.json"
        subprocess.run(  # noqa: S603 — executable/module are fixed; service is from CLIENTS
            [sys.executable, "-m", "scripts.export_openapi", service, str(exported)],
            cwd=ROOT,
            env={**os.environ, "PYTHONHASHSEED": "0"},
            check=True,
        )
        return json.loads(exported.read_text(encoding="utf-8"))


def normalize_wire_types(spec: dict[str, Any]) -> dict[str, Any]:
    """Preserve wire types while expressing dates/uploads in httpxgen's supported form.

    Named date refs avoid generated `date: date` annotation/parameter shadowing.
    FastAPI's OpenAPI 3.1 contentMediaType uploads become binary multipart parts.
    Neither transformation selects operations or changes permissions/URLs.
    """
    date_schema = {"type": "string", "format": "date"}
    schemas = spec.setdefault("components", {}).setdefault("schemas", {})
    if "CalendarDate" in schemas and schemas["CalendarDate"] != date_schema:
        raise ValueError("CalendarDate is reserved for the shared generated date scalar")
    used_date = False

    def visit(value: Any) -> None:
        nonlocal used_date
        if isinstance(value, dict):
            if value.get("type") == "string" and value.get("format") == "date":
                used_date = True
                value.pop("type")
                value.pop("format")
                value["$ref"] = "#/components/schemas/CalendarDate"
            if value.get("type") == "string" and value.get("contentMediaType") == "application/octet-stream":
                value["format"] = "binary"
            for key, child in value.items():
                if key == "properties":
                    for field in child.values():
                        visit(field)
                elif key not in ("example", "examples", "default", "const", "enum"):
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    for key, value in spec.items():
        if key != "components":
            visit(value)
    for section, entries in spec["components"].items():
        for name, value in entries.items():
            if section != "schemas" or name != "CalendarDate":
                visit(value)
    if used_date:
        schemas["CalendarDate"] = date_schema
    return spec


def client_schema(service: str, spec: dict[str, Any]) -> OpenAPISpec:
    spec = deepcopy(spec)
    receiver = Service(service.replace("_", "-"))
    if not spec.get("paths"):
        raise ValueError(f"{service}: no operations selected")
    for path, item in spec["paths"].items():
        for operation in item.values():
            verify_operation(receiver, path, operation, spec)
            # httpx.Auth supplies credentials on each request.
            operation["security"] = []
    spec["components"].pop("securitySchemes", None)
    return OpenAPISpec.model_validate(normalize_wire_types(spec))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--service", choices=CLIENTS, action="append")
    args = parser.parse_args()
    failed = False
    for service in args.service or CLIENTS:
        try:
            write_client(
                spec=client_schema(service, load_schema(service)),
                package_dir=ROOT / "src" / "clients" / service,
                package_name=f"src.clients.{service}",
                client_name=CLIENTS[service],
                http_client="httpx",
                check=args.check,
            )
        except (GenerationError, ValueError, TypeError, subprocess.CalledProcessError) as error:
            print(f"{service}: {error}", file=sys.stderr)
            failed = True
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
