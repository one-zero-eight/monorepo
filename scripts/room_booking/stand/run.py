"""Run directory of the booking stand: journal of planned bookings and the event log."""

import datetime as dtm
import json
import os
import secrets
import tempfile
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator

MSK = ZoneInfo("Europe/Moscow")
RUNS_ROOT = Path("reports/booking-stand")
TITLE_PREFIX = "TEST booking-stand"


class PlannedBooking(BaseModel):
    """One booking created by the stand. Saved before any write, so cleanup can always find it."""

    key: str
    operation_id: str
    title: str
    "Title without the `Auto: ` prefix; always contains the run marker and the operation id"
    start: dtm.datetime
    end: dtm.datetime
    occurrences: int = 1
    "Weekly occurrences; 1 means a single booking"
    uid: str | None = None
    outlook_booking_id: str | None = None
    creation_started: bool = False
    cleaned: bool = False

    @field_validator("start", "end")
    @classmethod
    def in_msk(cls, value: dtm.datetime) -> dtm.datetime:
        # A reloaded journal has fixed offsets; exchangelib accepts only zoneinfo time zones.
        return value.astimezone(MSK)

    def window(self, occurrence: int = 0) -> tuple[dtm.datetime, dtm.datetime]:
        offset = dtm.timedelta(weeks=occurrence)
        return self.start + offset, self.end + offset


class RunState(BaseModel):
    run_id: str
    scenario: str
    room_id: str
    observer_email: str | None
    created_at: dtm.datetime
    traffic_dirs: list[str] = Field(default_factory=list)
    bookings: list[PlannedBooking] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    passed: bool | None = None
    cleaned: bool | None = None

    @property
    def marker(self) -> str:
        "Unique text in every subject of this run"
        return f"{TITLE_PREFIX} {self.run_id}"


class Run:
    """`journal.json` is the current state (atomic, private); `events.jsonl` is the append-only history."""

    def __init__(self, directory: Path, state: RunState) -> None:
        self.directory = directory
        self.state = state

    @classmethod
    def create(cls, *, scenario: str, room_id: str, observer_email: str | None) -> Run:
        now = dtm.datetime.now(MSK)
        run_id = f"{now:%m%d%H%M}{secrets.token_hex(2)}"
        RUNS_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = RUNS_ROOT / f"{now:%Y%m%d-%H%M%S}-{scenario}-{run_id}"
        directory.mkdir(mode=0o700)
        run = cls(
            directory,
            RunState(
                run_id=run_id,
                scenario=scenario,
                room_id=room_id,
                observer_email=observer_email,
                created_at=now,
            ),
        )
        run.save()
        return run

    @classmethod
    def load(cls, directory: Path) -> Run:
        journal = directory / "journal.json"
        if journal.stat().st_uid != os.getuid() or journal.stat().st_mode & 0o077:
            raise PermissionError(f"{journal} must be private and owned by the current user")
        return cls(directory, RunState.model_validate_json(journal.read_text()))

    def save(self) -> None:
        with tempfile.NamedTemporaryFile("w", dir=self.directory, delete=False, encoding="utf-8") as output:
            output.write(self.state.model_dump_json(indent=2))
            output.flush()
            os.fsync(output.fileno())
        os.replace(output.name, self.directory / "journal.json")

    def event(self, step: str, *, echo: bool = True, **data: Any) -> None:
        """Append to `events.jsonl`; `echo=False` keeps repetitive events out of the console."""
        record = {"at": dtm.datetime.now(MSK).isoformat(timespec="seconds"), "step": step, **data}
        line = json.dumps(record, ensure_ascii=False, default=str)
        path = self.directory / "events.jsonl"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as output:
            output.write(line + "\n")
        if echo:
            print(line, flush=True)

    def warn(self, message: str) -> None:
        self.state.warnings.append(message)
        self.save()
        self.event("warning", message=message)
