"""Export local service contracts without running lifespan, databases, or network calls."""

import argparse
import importlib
import json
import os
from pathlib import Path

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


SERVICES = {name: f"src.{name}.app" for name in CLIENTS}
SERVICES["music_room_bot"] = "src.music_room_bot.webserver"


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
