# /// script
# requires-python = ">=3.14"
# dependencies = [
#     "colorlog>=6.12.0",
#     "exchangelib>=5.6.0",
#     "fastapi>=0.141.1",
#     "httpx>=0.28.1",
#     "playwright>=1.65.3",
#     "pydantic>=2.13.5",
#     "pytz>=2026.3.post1",
#     "pyyaml>=6.0.3",
#     "tzdata>=2026.2",
# ]
# ///

"""Live test stand for Schedule Assistant bookings in Outlook. See README.md next to this file.

Run from the repository root: `uv run --script scripts/room_booking/stand/__main__.py --help`.
"""

import argparse
import asyncio
import datetime as dtm
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts.room_booking.stand.browser import OwaViewer, Viewer
from scripts.room_booking.stand.driver import Driver
from scripts.room_booking.stand.exchange import StandExchange
from scripts.room_booking.stand.owa import write_storage_state
from scripts.room_booking.stand.run import RUNS_ROOT, Run
from scripts.room_booking.stand.scenarios import (
    SCENARIO_TITLES,
    SCENARIOS,
    Options,
    Stand,
    Verifier,
    default_not_before,
)
from scripts.room_booking.stand.traffic import print_traffic
from src.room_booking.modules.bookings.ews_traffic import capture_ews_traffic

SLOT_MINUTES = 5
SHOW_SLOT_MINUTES = 30
"A 5-minute event is a few pixels high in the OWA day view"


def load_room(room_id: str):
    from src.room_booking.modules.rooms.repository import room_repository

    room = room_repository.get_by_id(room_id)
    if room is None:
        raise SystemExit(f"Unknown room: {room_id}")
    return room


async def run_scenarios(args: argparse.Namespace) -> int:
    names = list(SCENARIOS) if args.scenario == "all" else [args.scenario]
    room = load_room(args.room)
    exchange = StandExchange(room, observer=args.observer)
    if args.show:
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError
        from playwright.async_api import async_playwright

        viewer = OwaViewer(
            exchange,
            pause_ms=args.pause_ms,
            final_pause_ms=args.final_pause_ms,
            playwright_factory=async_playwright,
            playwright_timeout_error=PlaywrightTimeoutError,
        )
    else:
        viewer = Viewer()
    # Windows open before anything is written: a missing browser stops the run here.
    await viewer.start()
    results = []
    try:
        for name in names:
            results.append((name, await run_scenario(name, args, exchange, viewer)))
    finally:
        summary = "; ".join(f"{name}: {'OK' if passed else 'ОШИБКА'}" for name, passed in results)
        await viewer.close(f"Готово. {summary or 'сценарии не запускались'}")
    return 0 if results and all(passed for _, passed in results) else 1


async def run_scenario(name: str, args: argparse.Namespace, exchange: StandExchange, viewer: Viewer) -> bool:
    room = exchange.room
    run = Run.create(scenario=name, room_id=room.id, observer_email=exchange.observer_email)
    with capture_ews_traffic(run.directory / "ews", "stand") as traffic_dir:
        run.state.traffic_dirs.append(str(traffic_dir))
        run.save()
        run.event("started", scenario=name, room=room.id, run_dir=run.directory)
        driver = Driver(room, exchange.participant_emails)
        options = Options(
            slot=dtm.timedelta(minutes=args.slot_minutes or (SHOW_SLOT_MINUTES if args.show else SLOT_MINUTES)),
            count=args.count,
            timeout_s=args.timeout,
            room_responses=args.room_responses,
            not_before=args.not_before or default_not_before(),
        )
        stand = Stand(run, exchange, driver, options, viewer)
        viewer.attach(run.directory)
        await stand.announce(f"Сценарий {name}: {SCENARIO_TITLES[name]}. Прогон {run.state.run_id}")
        try:
            await SCENARIOS[name](stand)
            run.state.passed = True
        except Exception as error:  # noqa: BLE001 — record the failure, then always clean up
            run.state.passed = False
            run.event("scenario_failed", error_type=type(error).__name__, error=str(error))
            (run.directory / "traceback.txt").write_text(traceback.format_exc())
            await stand.announce(f"Сценарий {name} НЕ прошёл: {error}")
        finally:
            run.state.cleaned = await stand.verifier.cleanup()
            run.save()
    run.event("finished", passed=run.state.passed, cleaned=run.state.cleaned, warnings=run.state.warnings)
    await stand.announce(
        f"Сценарий {name}: {'пройден' if run.state.passed else 'НЕ пройден'}, "
        f"уборка {'проверена' if run.state.cleaned else 'НЕ завершена — нужен cleanup'}"
    )
    return bool(run.state.passed and run.state.cleaned)


async def cleanup_run(directory: Path) -> int:
    run = Run.load(directory)
    room = load_room(run.state.room_id)
    exchange = StandExchange(room, observer=run.state.observer_email is not None)
    with capture_ews_traffic(directory / "ews", "cleanup") as traffic_dir:
        run.state.traffic_dirs.append(str(traffic_dir))
        verifier = Verifier(run, exchange, timeout_s=180, room_responses=frozenset(), viewer=Viewer())
        run.state.cleaned = await verifier.cleanup()
        run.save()
    run.event("cleanup_finished", cleaned=run.state.cleaned)
    return 0 if run.state.cleaned else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="stand", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="Run a live scenario against Outlook")
    run.add_argument("scenario", choices=[*SCENARIOS, "all"])
    run.add_argument("--execute", action="store_true", required=True, help="Confirm writing to the real Outlook")
    run.add_argument("--room", default="209")
    run.add_argument("--observer", action="store_true", help="Invite the room-booking service mailbox as well")
    run.add_argument(
        "--slot-minutes",
        type=int,
        help=f"Length of one booking (default: {SLOT_MINUTES}, with --show {SHOW_SLOT_MINUTES} to be visible in OWA)",
    )
    run.add_argument("--count", type=int, default=4, help="Bookings in bulk scenarios")
    run.add_argument("--timeout", type=int, default=180, help="Seconds to wait for each expected Outlook state")
    run.add_argument("--not-before", type=dtm.datetime.fromisoformat, help="Earliest start, with a timezone")
    run.add_argument(
        "--room-responses",
        type=lambda value: frozenset(value.split(",")),
        default=frozenset({"Accept", "Tentative"}),
        help="Room responses that count as booked (default: Accept,Tentative). Decline always fails",
    )

    run.add_argument("--show", action="store_true", help="Follow the scenario in visible OWA windows")
    run.add_argument("--pause-ms", type=int, default=4000, help="With --show: pause after every step")
    run.add_argument("--final-pause-ms", type=int, default=10000, help="With --show: pause before closing")

    cleanup = commands.add_parser("cleanup", help="Cancel and verify everything a previous run left")
    cleanup.add_argument("run_dir", type=Path)
    cleanup.add_argument("--execute", action="store_true", required=True)

    traffic = commands.add_parser("traffic", help="List captured EWS requests")
    traffic.add_argument("path", type=Path, nargs="?", default=RUNS_ROOT)
    traffic.add_argument("--operation", help="Only this SOAP operation, e.g. CreateItem")
    traffic.add_argument("--tag", help="Only tags starting with this, e.g. driver: or verify:")
    traffic.add_argument("--polling", action="store_true", help="Also show inbox poller requests")

    owa = commands.add_parser("owa-state", help="Sign in to OWA and save cookies for a Playwright browser")
    owa.add_argument("account", choices=["bmp", "observer"])
    owa.add_argument("--output", type=Path, help="Default: reports/booking-stand/owa-<account>.json")

    args = parser.parse_args()
    if args.command == "run":
        if args.not_before is not None and args.not_before.tzinfo is None:
            parser.error("--not-before must include a timezone")
        if args.pause_ms < 0 or args.final_pause_ms < 0:
            parser.error("Pauses must be nonnegative")
    return args


def main() -> int:
    args = parse_args()
    if args.command == "run":
        return asyncio.run(run_scenarios(args))
    if args.command == "cleanup":
        return asyncio.run(cleanup_run(args.run_dir))
    if args.command == "traffic":
        print_traffic(args.path, operation=args.operation, tag=args.tag, show_polling=args.polling)
        return 0
    output = args.output or RUNS_ROOT / f"owa-{args.account}.json"
    mailbox = write_storage_state(args.account, output)
    print(f"Signed in as {mailbox}; cookies saved to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
