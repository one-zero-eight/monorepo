"""Local-only Schedule Assistant soak: real jobs, Postgres, generated HTTP client and BMP routes.

The account methods simulate Exchange in memory. An EWS URL on localhost port 1 and an ASGI-only
HTTP transport prevent accidental production access. This exercises the real booking repositories
and queue plus signed S2S authorization, not Exchange wire behavior or room rules.
Use the disposable test Postgres instance; the ephemeral signing key/token never leave this process.
"""

# ruff: noqa: S101 — assertions are the soak's verification contract.
import argparse
import asyncio
import datetime as dtm
import itertools
import resource
import time as tm
import traceback
import uuid
from collections import Counter
from collections.abc import Generator, Iterator
from contextlib import contextmanager, suppress
from copy import deepcopy
from pathlib import Path
from threading import Event, Lock
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import exchangelib
import exchangelib.errors
import httpx
import psycopg
from fastapi import FastAPI
from joserfc import jwt
from joserfc.jwk import OKPKey
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import delete

from scripts.generate_local_internal_token import service_claims
from src.auth.service_to_service import ServiceToServiceAuth
from src.clients.room_booking import BmpDeleteRequest, RoomBookingClient
from src.common_config import ServiceToServiceSettings
from src.inh_accounts_sdk import InNoHassleAccounts
from src.room_booking.modules.bmp import routes as bmp_routes
from src.room_booking.modules.bmp.repository import BmpRepository, recurrence_to_xml
from src.room_booking.modules.rooms.repository import room_repository
from src.schedule_assistant.config import settings
from src.schedule_assistant.models import Base, BookingJobRow
from src.schedule_assistant.modules.bookings import jobs
from src.schedule_assistant.modules.bookings.client import HTTP_TIMEOUT_SECONDS, BookingClient
from src.schedule_assistant.modules.bookings.schemas import BookingJob, BookingJobItem, JobKind, JobStatus
from src.schedule_assistant.storage import clear_engine_cache, get_engine, open_session

MSK = ZoneInfo("Europe/Moscow")
START = dtm.datetime(2027, 1, 1, 7, tzinfo=MSK)
ADMIN_URL = "postgresql://postgres:test@127.0.0.1:35432/postgres"
MODES = ("baseline", "mixed", "replay", "stop", "restart", "stale", "throttle")
THROTTLE_BACK_OFF_S = 0.05
"Rounded up to a 1 s Retry-After by the BMP routes"


def append_log(report: Path, text: str) -> None:
    line = f"- **{dtm.datetime.now(MSK):%H:%M:%S MSK}** — {text}\n"
    with report.open("a", encoding="utf-8") as file:
        file.write(line)
    print(line.rstrip(), flush=True)


class Query:
    def __init__(self, items: list[Any]) -> None:
        self.items = items

    def only(self, *_fields: str) -> Query:
        return self

    def __iter__(self) -> Iterator[Any]:
        return iter(self.items)


class ExchangeSimulator:
    def __init__(self) -> None:
        self.repository = BmpRepository("http://127.0.0.1:1/EWS/Exchange.asmx", "stand@example.test", "not-real")
        self.calendar = MagicMock(spec=exchangelib.folders.Calendar)
        self.calendar.account = self.repository.account
        self.calendar.filter.side_effect = self.find
        account = self.repository.account
        self.mocks = (
            self.calendar.filter,
            MagicMock(side_effect=self.fetch),
            MagicMock(side_effect=self.create),
            MagicMock(side_effect=self.update),
            MagicMock(side_effect=self.remove),
        )
        _, account.fetch, account.bulk_create, account.bulk_update, account.bulk_delete = self.mocks
        self.lock = Lock()
        self.reset("baseline")

    def reset(self, mode: str) -> None:
        with self.lock:
            self.mode = mode
            self.items: dict[str, Any] = {}
            self.operation_ids: set[str] = set()
            self.calls: Counter[str] = Counter()
            self.serial = itertools.count(1)
            self.stale_seen: set[str] = set()
            self.entered = Event()
            self.release = Event()
            for method in self.mocks:
                method.reset_mock()

    def find(self, *_args: Any, **kwargs: Any) -> Query:
        with self.lock:
            self.calls["FindItem"] += 1
            operation_ids = kwargs.get("operation_id__in")
            return Query(
                [
                    deepcopy(item)
                    for item in self.items.values()
                    if operation_ids is None or item.operation_id in operation_ids
                ]
            )

    def fetch(self, ids: list[Any], **_kwargs: Any) -> list[Any]:
        with self.lock:
            self.calls["GetItem"] += 1
            items = []
            for identity in ids:
                item_id = identity[0] if isinstance(identity, tuple) else identity.id
                item = self.items.get(item_id)
                if item is None:
                    items.append(exchangelib.errors.ErrorItemNotFound("synthetic missing item"))
                else:
                    items.append(deepcopy(item))
            return items

    def throttle(self, *, executed: bool) -> None:
        """In `throttle` mode, answer ErrorServerBusy for some writes: before running them (as Exchange
        does), or after (as when a later request of the same BMP call was throttled)."""
        if self.mode != "throttle":
            return
        writes = self.calls["writes"] + (0 if executed else 1)
        self.calls["writes"] = writes
        if (not executed and writes % 4 == 0) or (executed and writes % 7 == 0):
            self.calls["throttled_after" if executed else "throttled"] += 1
            raise exchangelib.errors.ErrorServerBusy("synthetic throttling", back_off=THROTTLE_BACK_OFF_S)

    def create(self, _folder: Any, items: list[Any], **kwargs: Any) -> list[Any]:
        assert kwargs["send_meeting_invitations"] == "SendToAllAndSaveCopy"
        with self.lock:
            self.calls["CreateItem"] += 1
            first = self.calls["CreateItem"] == 1
        if first and self.mode in {"stop", "restart"}:
            self.entered.set()
            if not self.release.wait(timeout=15):
                raise RuntimeError("The local harness did not release the first in-flight batch")
        results = []
        with self.lock:
            self.throttle(executed=False)
            for item in items:
                assert item.operation_id not in self.operation_ids, "duplicate invitation"
                seq = next(self.serial)
                if self.mode == "mixed" and seq % 17 == 0:
                    self.calls["rejected"] += 1
                    results.append(exchangelib.errors.ErrorInvalidRecipients("synthetic invalid recipient"))
                    continue
                item_id = f"stand-{seq}"
                fields = {
                    name: deepcopy(getattr(item, name))
                    for name in (
                        "operation_id",
                        "subject",
                        "start",
                        "end",
                        "recurrence",
                        "categories",
                        "location",
                        "resources",
                        "required_attendees",
                    )
                }
                room = fields["resources"][0]
                room.response_type = ("Accept", "Tentative", "Decline")[seq % 3]
                if self.mode == "mixed" and seq % 23 == 0:
                    room.response_type = "NoResponseReceived"
                saved = SimpleNamespace(
                    id=item_id,
                    serial=seq,
                    changekey="1",
                    uid=f"uid-{seq}",
                    modified_occurrences=[],
                    deleted_occurrences=[],
                    **fields,
                )
                self.items[item_id] = saved
                self.operation_ids.add(item.operation_id)
                results.append(SimpleNamespace(id=item_id, changekey="1"))
            self.throttle(executed=True)
            return results

    def update(self, items: list[tuple[Any, list[str]]], **kwargs: Any) -> list[Any]:
        assert kwargs["send_meeting_invitations_or_cancellations"] == "SendToAllAndSaveCopy"
        with self.lock:
            self.calls["UpdateItem"] += 1
            self.throttle(executed=False)
            results = []
            for item, fields in items:
                old = self.items[item.id]
                if self.mode == "stale" and old.serial % 5 == 0 and item.id not in self.stale_seen:
                    self.stale_seen.add(item.id)
                    old.changekey = str(int(old.changekey) + 1)
                if item.changekey != old.changekey:
                    self.calls["stale_conflict"] += 1
                    results.append(exchangelib.errors.ErrorIrresolvableConflict("synthetic changekey race"))
                    continue
                assert item.uid == old.uid
                for name in fields:
                    setattr(old, name, deepcopy(getattr(item, name)))
                old.changekey = str(int(old.changekey) + 1)
                results.append((old.id, old.changekey))
            self.throttle(executed=True)
            return results

    def remove(self, ids: list[tuple[str, None]], **kwargs: Any) -> list[bool | Exception]:
        assert kwargs["send_meeting_cancellations"] == "SendToAllAndSaveCopy"
        with self.lock:
            self.calls["DeleteItem"] += 1
            self.throttle(executed=False)
            results: list[bool | Exception] = [
                True if self.items.pop(item_id, None) is not None else exchangelib.errors.ErrorItemNotFound("gone")
                for item_id, _ in ids
            ]
            self.throttle(executed=True)
            return results


@contextmanager
def disposable_database() -> Generator[None]:
    name = f"booking_soak_{uuid.uuid4().hex[:12]}"
    print(f"Local isolated soak database: {name}", flush=True)
    with psycopg.connect(ADMIN_URL, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    url = f"postgresql+psycopg://postgres:test@127.0.0.1:35432/{name}"
    try:
        with patch.object(settings, "db_url", SecretStr(url)):
            engine = get_engine()
            Base.metadata.create_all(engine)
            try:
                yield
            finally:
                engine.dispose()
                clear_engine_cache()
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def make_payloads(count: int, cycle: int, rooms: list[str]) -> list[dict[str, Any]]:
    result = []
    for index in range(count):
        room_id = rooms[index % len(rooms)]
        slot = index // len(rooms)
        start = START + dtm.timedelta(days=slot // 36, minutes=20 * (slot % 36))
        end = start + dtm.timedelta(minutes=15)
        payload: dict[str, Any] = {
            "operation_id": f"soak.{cycle}.{index}",
            "title": f"STAND local only {cycle}/{index}",
            "room_id": room_id,
            "start": start.isoformat(),
            "end": end.isoformat(),
        }
        if index % 4 == 0:
            payload["recurrence"] = {
                "kind": "weekly_until",
                "weekday": start.strftime("%A").lower(),
                "start_date": start.date().isoformat(),
                "until_date": (start.date() + dtm.timedelta(weeks=3)).isoformat(),
            }
        result.append(payload)
    return result


def job_item(index: int, payload: dict[str, Any], booking_id: str | None = None) -> BookingJobItem:
    return BookingJobItem(
        index=index,
        title=payload["title"],
        room_id=payload["room_id"],
        start=dtm.datetime.fromisoformat(payload["start"]),
        end=dtm.datetime.fromisoformat(payload["end"]),
        recurring=bool(payload.get("recurrence")),
        booking_id=booking_id,
        request=payload,
    )


async def wait_job(job_id: str) -> BookingJob:
    async with asyncio.timeout(240):
        while True:
            record = jobs.get_job(job_id)
            assert record is not None
            if record.status != JobStatus.RUNNING:
                return record
            await asyncio.sleep(0.075)


async def exercise(
    sim: ExchangeSimulator,
    client: BookingClient,
    http: httpx.AsyncClient,
    rooms: list[str],
    mode: str,
    cycle: int,
    count: int,
) -> str:
    sim.reset(mode)
    with open_session() as session:
        session.execute(delete(BookingJobRow))
        session.commit()
    payloads = make_payloads(count, cycle, rooms)
    started = tm.monotonic()
    book = jobs.create_job(
        f"book-{cycle}",
        JobKind.BOOK,
        [job_item(i, row) for i, row in enumerate(payloads)],
        "stand@example.test",
        booking_client=client,
    )
    if mode in {"stop", "restart"}:
        try:
            assert await asyncio.to_thread(sim.entered.wait, 10), "first batch did not enter the fake Transport"
            if mode == "stop":
                jobs.request_stop(book.job_id)
                with suppress(jobs.JobRunningError):
                    jobs.create_job(
                        f"other-{cycle}",
                        JobKind.BOOK,
                        [job_item(0, payloads[0])],
                        "stand@example.test",
                        booking_client=client,
                    )
                    raise AssertionError("Two active jobs started")
            else:
                await jobs.stop_background_jobs()
                jobs.resume_jobs(booking_client=client)
        finally:
            sim.release.set()
    book = await wait_job(book.job_id)
    book_elapsed = tm.monotonic() - started
    counts = {key.value: value for key, value in book.counts.items() if value}
    if mode == "stop":
        in_flight = min(count, jobs.SEND_CHUNK)
        assert book.status == JobStatus.STOPPED and counts.get("skipped", 0) == count - in_flight
        assert len(sim.items) == in_flight and sim.calls["CreateItem"] == 1
    else:
        assert book.status == JobStatus.DONE
        assert len(sim.items) + sim.calls["rejected"] == count
        assert all(item.booking_id in sim.items or item.booking_id is None for item in book.items)
        if mode == "mixed":
            assert counts.get("error", 0) == sum(i % 17 == 0 for i in range(1, count + 1))
        else:
            assert not counts.get("error") and sum(counts.values()) == count

    if mode == "replay":
        creates = sim.calls["CreateItem"]
        replayed = await client.create_bookings(payloads[:50])
        assert all(result.existed for result in replayed)
        if count >= 51:
            # Deliberately invalid raw request: exercise the receiver batch bound after real signed S2S auth.
            oversized = await http.post(
                "/s2s/bmp/bookings",
                json=payloads[:51],
            )
            assert oversized.status_code == 422
        assert sim.calls["CreateItem"] == creates

    changes = []
    expected = {}
    for i, item in enumerate(book.items):
        if not item.booking_id:
            continue
        old = sim.items[item.booking_id]
        assert item.room_id is not None
        dest = rooms[(rooms.index(item.room_id) + 1) % len(rooms)]
        target = {**item.request, "booking_id": item.booking_id, "room_id": dest}
        target.pop("operation_id")
        if pattern := target.get("recurrence"):
            target["room_id"] = item.room_id
            target["recurrence"] = {
                **pattern,
                "until_date": (dtm.date.fromisoformat(pattern["until_date"]) - dtm.timedelta(days=7)).isoformat(),
            }
        else:
            for key in ("start", "end"):
                target[key] = (dtm.datetime.fromisoformat(target[key]) + dtm.timedelta(days=1, minutes=10)).isoformat()
        target["expected"] = {
            "room_id": item.room_id,
            "start": old.start.isoformat(),
            "end": old.end.isoformat(),
            "recurrence": recurrence_to_xml(old.recurrence, version=sim.repository.account.version),
        }
        changes.append(job_item(i, target))
        expected[item.booking_id] = (old.uid, target)
    update_start = tm.monotonic()
    changed = jobs.create_job(f"update-{cycle}", JobKind.UPDATE, changes, "stand@example.test", booking_client=client)
    changed = await wait_job(changed.job_id)
    update_elapsed = tm.monotonic() - update_start
    assert changed.status == JobStatus.DONE and all(item.state == "updated" for item in changed.items), changed.error
    for item_id, (uid, target) in expected.items():
        actual = sim.items[item_id]
        assert (actual.uid, actual.start, actual.end) == (
            uid,
            dtm.datetime.fromisoformat(target["start"]),
            dtm.datetime.fromisoformat(target["end"]),
        )
        room = room_repository.get_by_email(actual.resources[0].mailbox.email_address)
        assert room is not None and room.id == target["room_id"]
        if target.get("recurrence"):
            assert actual.recurrence.boundary.end.isoformat() == target["recurrence"]["until_date"]
    if mode == "stale":
        assert sim.calls["stale_conflict"] == count // 5
    delete_start = tm.monotonic()
    cancel = jobs.create_job(
        f"cancel-{cycle}",
        JobKind.CANCEL,
        [job_item(i, row.request, row.booking_id) for i, row in enumerate(changed.items)],
        "stand@example.test",
        booking_client=client,
    )
    cancel = await wait_job(cancel.job_id)
    assert cancel.status == JobStatus.DONE and all(item.state == "cancelled" for item in cancel.items)
    assert not sim.items
    # Deletion replay must be a successful no-op.
    if mode == "replay":
        assert all(row.deleted for row in await client.delete_bookings([BmpDeleteRequest(booking_id="already-gone")]))
    if mode == "throttle":
        # Both kinds happened, and the asserts above found no duplicate and no unapplied change.
        assert sim.calls["throttled"] and sim.calls["throttled_after"]
    return (
        f"цикл {cycle}, `{mode}`, **{count}** слотов: отправка {book_elapsed:.2f} с, обновление {update_elapsed:.2f} с, "
        f"уборка {tm.monotonic() - delete_start:.2f} с; итог отправки `{counts}`, обновлено {len(changes)}, "
        f"счётчики симулятора `{dict(sim.calls)}`, остаток 0; RSS пиковый {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MiB."
    )


async def run_soak(args: argparse.Namespace) -> int:
    rooms = [room.id for room in room_repository.get_all(include_red=True)[:12]]
    assert len(rooms) > 1
    app = FastAPI()
    app.include_router(bmp_routes.router)
    key = OKPKey.generate_key("Ed25519", {"kid": "local-soak"})
    verifier = InNoHassleAccounts(service_name="room-booking", environment="testing")
    verifier.key_set = {"keys": [key.as_dict(private=False)]}
    app.state.inh_accounts = verifier
    sender = InNoHassleAccounts(service_name="schedule-assistant", environment="testing")
    token = jwt.encode(
        {"alg": "Ed25519", "kid": key.kid},
        {
            **service_claims(sub="local-soak", scope="room-booking/s2s", act_sub="all"),
            "iss": "innohassle-internal-dev",
            "aud": "room-booking",
            "iat": dtm.datetime.now(dtm.UTC),
            "exp": int(args.until.timestamp()) + 15 * 60,
        },
        key,
        algorithms=["Ed25519"],
    )
    integration = ServiceToServiceSettings(api_url="http://stand.invalid", local_token=SecretStr(token))
    auth = ServiceToServiceAuth(sender, integration, audience="room-booking")
    http = httpx.AsyncClient(base_url=auth.api_url, auth=auth, transport=httpx.ASGITransport(app=app))
    client = BookingClient(RoomBookingClient(http, auth.api_url, timeout=HTTP_TIMEOUT_SECONDS))
    sim = ExchangeSimulator()
    due = args.until
    counts = args.counts
    modes = args.modes
    append_log(
        args.report,
        f"Локальный прогон запущен до {due:%H:%M:%S %z}; циклы `{modes}`, размеры `{counts}`. БД изолирована, живой Exchange недоступен этому процессу.",
    )
    succeeded = 0
    failures = 0
    total = 0
    try:
        with (
            disposable_database(),
            patch.object(bmp_routes, "bmp_repository", sim.repository),
            patch.object(exchangelib.Account, "calendar", property(lambda _account: sim.calendar)),
            patch.object(jobs, "STOP_CHECK_S", 0.05),
        ):
            for cycle in itertools.count(1):
                if dtm.datetime.now(MSK) >= due:
                    break
                mode = modes[(cycle - 1) % len(modes)]
                sweep, position = divmod(cycle - 1, len(modes))
                count = counts[(sweep + position) % len(counts)]
                tick = tm.monotonic()
                total += count
                try:
                    result = await exercise(sim, client, http, rooms, mode, cycle, count)
                except Exception as error:  # noqa: BLE001 — keep failures visible and continue the other local scenarios
                    failures += 1
                    traceback.print_exc()
                    await jobs.stop_background_jobs()
                    append_log(
                        args.report,
                        f"**Сбой** цикла {cycle} `{mode}` ({count} слотов): `{type(error).__name__}: {error}`.",
                    )
                else:
                    succeeded += 1
                    append_log(args.report, result)
                await asyncio.sleep(
                    max(0, min((due - dtm.datetime.now(MSK)).total_seconds(), args.period - (tm.monotonic() - tick)))
                )
    finally:
        await http.aclose()
        await sender.aclose()
        await verifier.aclose()
        append_log(
            args.report,
            f"Итог локального прогона: **{succeeded}** циклов прошли, **{failures}** сбоев, **{total}** входных слотов суммарно. Это не число бронирований в боевом Exchange.",
        )
    return failures


def main() -> None:
    if not __debug__:
        raise RuntimeError("Run without -O so the scenario assertions are executed")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--until", type=dtm.datetime.fromisoformat, required=True, help="Absolute ISO datetime including a timezone"
    )
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--counts", default="320,600,900,1200,1600,2000")
    parser.add_argument("--modes", default=",".join(MODES))
    parser.add_argument("--period", type=float, default=120, help="Minimum number of seconds between cycles")
    args = parser.parse_args()
    if args.until.tzinfo is None or args.until <= dtm.datetime.now(MSK):
        parser.error("--until must be in the future and include a timezone")
    try:
        args.counts = [int(value) for value in args.counts.split(",")]
    except ValueError:
        parser.error("--counts must contain comma-separated positive integers")
    if any(value <= 0 for value in args.counts) or args.period <= 0:
        parser.error("--counts and --period must be positive")
    args.modes = args.modes.split(",")
    if any(mode not in MODES for mode in args.modes):
        parser.error(f"--modes must be selected from {', '.join(MODES)}")
    if asyncio.run(run_soak(args)):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
