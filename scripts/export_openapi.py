"""Export local service contracts without running lifespan, databases, or network calls."""

import argparse
import importlib
import json
import os
from pathlib import Path

SERVICES = {
    "clubs": "src.clubs.app",
    "events": "src.events.app",
    "room_booking": "src.room_booking.app",
    "schedule": "src.schedule.app",
    "maps": "src.maps.app",
    "when2meet": "src.when2meet.app",
    "schedule_assistant": "src.schedule_assistant.app",
    "music_room": "src.music_room.app",
    "music_room_bot": "src.music_room_bot.webserver",
    "printers": "src.printers.app",
}


def export_schema(service: str) -> str:
    # Codegen uses public placeholder settings, never developer credentials.
    os.environ["SETTINGS_PATH"] = str(Path(__file__).absolute().parent.parent / "settings.example.yaml")
    from scripts.service_openapi import select_service_operations

    app = importlib.import_module(SERVICES[service]).app
    return json.dumps(select_service_operations(service, app), indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=SERVICES)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(export_schema(args.service), encoding="utf-8")


if __name__ == "__main__":
    main()
