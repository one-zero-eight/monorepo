"""Visible Outlook Web App windows that follow a running scenario (`run --show`).

One Chrome window per mailbox:

- organizer (BMP): the booking itself, opened by its item id — subject, time, attendees and their
  responses. Its calendar view is not used: BMP's OWA shows the room calendars selected by whoever
  uses it, and changing that selection would change a shared setting;
- room: its calendar for the day, opened by BMP (which has access to room mailboxes);
- observer (with `--observer`): its copy of the booking, found through EWS by UID and time. Its
  calendar view has the same problem as BMP's: it shows other selected calendars.

At every checked state the windows reload, scroll to the booking, outline it, show a caption and
pause. The windows only display: all facts are still established by the EWS checks of the scenario.
"""

import asyncio
import datetime as dtm
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.room_booking.stand.exchange import StandExchange, in_thread
from scripts.room_booking.stand.owa import OWA_URL, OwaAccount, sign_in
from scripts.room_booking.stand.run import MSK, PlannedBooking

# OWA serves the light version to `HeadlessChrome` and unknown browsers.
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
# The room window is opened by BMP, whose OWA is in Russian (the language is a mailbox setting).
MONTHS_GENITIVE = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)
MONTHS_NOMINATIVE = (
    "Январь",
    "Февраль",
    "Март",
    "Апрель",
    "Май",
    "Июнь",
    "Июль",
    "Август",
    "Сентябрь",
    "Октябрь",
    "Ноябрь",
    "Декабрь",
)
OWA_LOAD_TIMEOUT_MS = 90_000
"The observer mailbox is large: its OWA takes up to half a minute to open"

CAPTION_SCRIPT = """
([title, text]) => {
  let box = document.getElementById("booking-stand-caption");
  if (!box) {
    box = document.createElement("div");
    box.id = "booking-stand-caption";
    Object.assign(box.style, {
      position: "fixed", left: "12px", right: "12px", bottom: "12px", zIndex: "2147483647",
      padding: "10px 14px", borderRadius: "8px", background: "rgba(17, 24, 39, 0.9)", color: "#fff",
      font: "15px/1.4 system-ui, sans-serif", whiteSpace: "pre-wrap", pointerEvents: "none",
    });
    document.body.appendChild(box);
  }
  box.textContent = title + "\\n" + text;
}
"""
# The day grid scrolls through 24 equal hours; hour labels differ by mailbox language.
SCROLL_TO_HOUR_SCRIPT = """
(hour) => {
  const grid = document.querySelector(".scrollContainer");
  if (grid) grid.scrollTop = (grid.scrollHeight / 24) * hour - grid.clientHeight / 3;
}
"""
DAY_GRID = ".scrollContainer"
OUTLINE_SCRIPT = """
(element) => {
  // The text node sits in a few wrappers; outline the event box, not the whole day column.
  let box = element;
  while (box.parentElement && box.parentElement.getBoundingClientRect().height > 0
         && box.parentElement.getBoundingClientRect().height < 400) {
    box = box.parentElement;
  }
  box.style.outline = "4px solid #e11d48";
  box.style.outlineOffset = "1px";
  box.scrollIntoView({ block: "center" });
}
"""


def day_label(date: dtm.date) -> str:
    "Day heading and mini-calendar label in Russian OWA, e.g. `8 декабря 2026 г.`"
    return f"{date.day} {MONTHS_GENITIVE[date.month - 1]} {date.year} г."


@dataclass
class Pane:
    slug: str
    title: str
    account: OwaAccount
    mailbox_path: str | None
    "`` for the signed-in mailbox's calendar, `<email>/` for another mailbox, None for the booking item"
    position: tuple[int, int]
    size: tuple[int, int]
    page: Any = None

    def calendar_url(self) -> str:
        # OWA ignores a date in the URL and always opens today; the day is picked in the mini calendar.
        return f"{OWA_URL}{self.mailbox_path or ''}#path=/calendar/view/Day"


def item_url(item_id: str) -> str:
    return (
        f"{OWA_URL}?ItemID={urllib.parse.quote(item_id, safe='')}"
        "&exvsurl=1&viewmodel=ICalendarItemDetailsViewModelFactory"
    )


class Viewer:
    """No windows: `run` without `--show`."""

    async def start(self) -> None:
        pass

    def attach(self, directory: Path) -> None:
        pass

    async def announce(self, text: str) -> None:
        pass

    async def show(self, text: str, booking: PlannedBooking, start: dtm.datetime) -> None:
        pass

    async def close(self, text: str) -> None:
        pass


class OwaViewer(Viewer):
    def __init__(
        self,
        exchange: StandExchange,
        *,
        pause_ms: int,
        final_pause_ms: int,
        playwright_factory: Callable[[], Any],
        playwright_timeout_error: type[Exception],
    ) -> None:
        self.exchange = exchange
        self._playwright_factory = playwright_factory
        self._playwright_timeout_error = playwright_timeout_error
        self.pause = pause_ms / 1000
        self.final_pause = final_pause_ms / 1000
        self.step = 0
        self.panes = [
            Pane("organizer", f"Организатор {exchange.organizer_email}: бронь", "bmp", None, (0, 0), (960, 1050)),
            Pane(
                "room",
                f"Аудитория {exchange.room.id}: {exchange.room.resource_email}",
                "bmp",
                f"{exchange.room.resource_email}/",
                (960, 0),
                (960, 1050),
            ),
        ]
        if exchange.observer_email:
            self.panes.append(
                Pane(
                    "observer",
                    f"Наблюдатель {exchange.observer_email}: его копия",
                    "observer",
                    None,
                    (0, 1080),
                    (1920, 1050),
                )
            )
        self._playwright: Any = None
        self._browsers: list[Any] = []
        self._screens: Path | None = None

    def attach(self, directory: Path) -> None:
        "Save screenshots of every checked state into this run directory"
        self._screens = directory / "screens"
        self._screens.mkdir(mode=0o700, exist_ok=True)

    async def start(self) -> None:
        self._playwright = await self._playwright_factory().start()
        states: dict[str, Any] = {}
        for pane in self.panes:
            if pane.account not in states:
                states[pane.account] = (await asyncio.to_thread(sign_in, pane.account))[1]
            browser = await self._playwright.chromium.launch(
                channel="chrome",
                headless=False,
                args=[
                    # Window positions are honoured only under X11 (XWayland on a Wayland desktop).
                    "--ozone-platform=x11",
                    f"--window-position={pane.position[0]},{pane.position[1]}",
                    f"--window-size={pane.size[0]},{pane.size[1]}",
                    # OWA needs about 1200 CSS pixels; half a 1920 screen fits at 80 %.
                    f"--force-device-scale-factor={0.8 if pane.size[0] < 1200 else 1}",
                ],
            )
            self._browsers.append(browser)
            context = await browser.new_context(
                storage_state=states[pane.account], user_agent=USER_AGENT, locale="ru-RU", no_viewport=True
            )
            pane.page = await context.new_page()
        today = dtm.datetime.now(MSK).date()
        await self._each(lambda pane: self._open(pane, today, None))
        observer = ", внизу копия наблюдателя" if len(self.panes) > 2 else ""
        await self._caption(
            f"Окна открыты: слева бронь у организатора, справа календарь аудитории{observer}. Бронь обводится красным."
        )
        await asyncio.sleep(self.pause)

    async def announce(self, text: str) -> None:
        await self._caption(text)
        await asyncio.sleep(self.pause)

    async def show(self, text: str, booking: PlannedBooking, start: dtm.datetime) -> None:
        start = start.astimezone(MSK)
        await self._each(lambda pane: self._open(pane, start.date(), (booking, start)))
        await self._caption(text)
        if self._screens is not None:
            screens = self._screens
            await self._each(lambda pane: pane.page.screenshot(path=screens / f"{self.step:03d}-{pane.slug}.png"))
        await asyncio.sleep(self.pause)

    async def close(self, text: str) -> None:
        if self._playwright is None:
            return
        await self._caption(text)
        await asyncio.sleep(self.final_pause)
        for browser in self._browsers:
            await browser.close()
        await self._playwright.stop()

    async def _each(self, action: Any) -> None:
        await asyncio.gather(*(action(pane) for pane in self.panes))

    async def _caption(self, text: str) -> None:
        self.step += 1
        line = f"[{self.step}] {text}"
        print(f"▶ {line}", flush=True)
        await self._each(lambda pane: pane.page.evaluate(CAPTION_SCRIPT, [pane.title, line]))

    async def _open(self, pane: Pane, date: dtm.date, target: tuple[PlannedBooking, dtm.datetime] | None) -> None:
        if pane.mailbox_path is None:
            await self._open_item(pane, target)
            return
        # A full load every time: OWA keeps a loaded calendar view without fetching it again.
        await pane.page.goto("about:blank")
        await pane.page.goto(pane.calendar_url())
        await pane.page.locator(DAY_GRID).first.wait_for(timeout=OWA_LOAD_TIMEOUT_MS)
        # The mini calendar renders after the grid.
        await pane.page.locator('[role="gridcell"][aria-label]').first.wait_for(timeout=OWA_LOAD_TIMEOUT_MS)
        label = day_label(date)
        cell = pane.page.locator(f'[role="gridcell"][aria-label="{label}"]')
        if not await cell.count():
            # The mini calendar shows another month: its arrow is labelled «… Перейти к <month> <year>».
            month = f"{MONTHS_NOMINATIVE[date.month - 1]} {date.year}"
            await pane.page.locator(f'[aria-label$="Перейти к {month}"]').first.click()
        await cell.first.click()
        await pane.page.get_by_text(label, exact=True).first.wait_for(timeout=OWA_LOAD_TIMEOUT_MS)
        await pane.page.wait_for_timeout(1500)
        if target is None:
            return
        booking, start = target
        # The room shows the subject with the organizer's name prepended; the operation id is in every copy.
        event = pane.page.get_by_text(booking.operation_id).first
        if await event.count():
            await event.evaluate(OUTLINE_SCRIPT)
        else:
            await pane.page.evaluate(SCROLL_TO_HOUR_SCRIPT, start.hour)

    async def _open_item(self, pane: Pane, target: tuple[PlannedBooking, dtm.datetime] | None) -> None:
        item_id = None
        booking: PlannedBooking | None = None
        if target is not None:
            booking, start = target
            item_id = (
                booking.outlook_booking_id
                if pane.slug == "organizer"
                else await in_thread("viewer", self.exchange.observer_copy_id, booking, start)
            )
        if booking is None or item_id is None:
            await pane.page.goto("about:blank")
            return
        await pane.page.goto(item_url(item_id))
        subject = pane.page.get_by_text(booking.operation_id).first
        try:
            await subject.wait_for(timeout=20_000)
        except self._playwright_timeout_error:
            # After a cancellation the item is gone and OWA says so: that page is what we show.
            return
        await subject.evaluate(OUTLINE_SCRIPT)
