"""Readable listing of a captured EWS traffic directory (see src/room_booking/modules/bookings/ews_traffic.py)."""

import json
from pathlib import Path

POLLING_OPERATIONS = {"GetEvents"}
"Inbox poller requests: many per second, hidden unless asked for"


def index_files(path: Path) -> list[Path]:
    """`path` is a capture directory, a run directory, or any directory above them."""
    if (path / "index.jsonl").exists():
        return [path / "index.jsonl"]
    return sorted(path.rglob("index.jsonl"))


def print_traffic(path: Path, *, operation: str | None, tag: str | None, show_polling: bool) -> None:
    for index in index_files(path):
        print(f"# {index.parent}")
        hidden = 0
        for line in index.read_text().splitlines():
            entry = json.loads(line)
            if operation and entry["operation"] != operation:
                continue
            if tag and not (entry["tag"] or "").startswith(tag):
                continue
            if not show_polling and entry["operation"] in POLLING_OPERATIONS:
                hidden += 1
                continue
            if entry["operation"] is None:
                print(f"{entry['seq']:>6} {entry['at'][11:23]} {'ERROR':<24} {entry['error_file']}")
                continue
            codes = ",".join(code for code in entry["response_codes"] if code != "NoError") or "NoError"
            print(
                f"{entry['seq']:>6} {entry['at'][11:23]} {entry['operation']:<24} {entry['status_code']} "
                f"{entry['response_time'] or 0:6.2f}s {codes:<28} {entry['tag'] or '-':<26} "
                f"{' '.join(entry['request_emails'])}"
            )
        if hidden:
            print(f"# {hidden} polling requests hidden ({', '.join(sorted(POLLING_OPERATIONS))}); --polling shows them")
