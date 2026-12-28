__all__ = ["printing_repository"]

import asyncio
import os
import pathlib
import re
import time as tm
from asyncio import Task
from tempfile import _TemporaryFileWrapper

import bs4
import cups
import httpx
from cachetools import TTLCache

from src.logging_ import logger
from src.printers.config import settings
from src.printers.config_schema import Printer
from src.printers.modules.printing.schemas import JobAttributes, PrinterStatus, PrintingOptions
from src.printers.temp_files import TEMPFILE_EXPIRATION


# noinspection PyMethodMayBeStatic
class PrintingRepository:
    server: cups.Connection

    def __init__(self) -> None:
        # Cache printer paper status for 5 minutes
        self._printer_paper_status_cache = TTLCache(maxsize=100, ttl=5 * 60)
        # Cache printer toner status for 5 minutes
        self._printer_toner_status_cache = TTLCache(maxsize=100, ttl=5 * 60)

        self.tempfiles: dict[tuple[str, str], tuple[_TemporaryFileWrapper[bytes], Task[None]]] = {}
        self.tempfile_expiration_time = TEMPFILE_EXPIRATION.total_seconds()
        self.jobs = TTLCache(maxsize=10_000, ttl=self.tempfile_expiration_time)

    def connect(self, server: str | None, port: int | None, user: str | None, password: str | None) -> None:
        """Connect to CUPS, called from the API lifespan."""
        # Settings should be set before calling cups.Connection()
        if server is not None:
            cups.setServer(server)
        if port is not None:
            cups.setPort(port)
        if user is not None:
            cups.setUser(user)
        if password is not None:

            def callback(prompt):
                logger.info(prompt)
                return password

            cups.setPasswordCB(callback)

        self.server = cups.Connection()

    def store_tempfile(self, innohassle_user_id, f):
        self.tempfiles[(innohassle_user_id, pathlib.Path(f.name).name)] = (
            f,
            asyncio.create_task(self.wait_for_tempfile_expiration(innohassle_user_id, f)),
        )

    async def wait_for_tempfile_expiration(self, innohassle_user_id, f):
        await asyncio.sleep(self.tempfile_expiration_time)
        self.remove_tempfile(innohassle_user_id, pathlib.Path(f.name).name, True)

    def remove_tempfile(self, innohassle_user_id, filename, expired=False):
        if (innohassle_user_id, filename) in self.tempfiles:
            self.tempfiles[(innohassle_user_id, filename)][0].close()
            try:
                os.unlink(self.get_tempfile_path(innohassle_user_id, filename))
            except FileNotFoundError:
                pass
            if not expired:
                self.tempfiles[(innohassle_user_id, filename)][1].cancel()
            del self.tempfiles[(innohassle_user_id, filename)]
            return True

    async def close(self) -> None:
        """Cancel expiry tasks and release all prepared files before the process directory is removed."""
        tasks = [task for _, task in self.tempfiles.values()]
        for user_id, filename in list(self.tempfiles):
            self.remove_tempfile(user_id, filename)
        await asyncio.gather(*tasks, return_exceptions=True)
        self.jobs.clear()

    def get_tempfile_path(self, innohassle_user_id, filename):
        return self.tempfiles[(innohassle_user_id, filename)][0].name

    def get_printer(self, cups_name: str) -> Printer | None:
        for elem in settings.printers_list:
            if elem.cups_name == cups_name:
                return elem
        return None

    async def get_printer_status(self, printer: Printer, use_cache: bool = True) -> PrinterStatus:
        toner_percentage = None  # self._fetch_toner_status(printer, use_cache) - shows 0 for our printers
        paper_percentage = None

        async with httpx.AsyncClient() as client:
            offline = await self._is_printer_offline(printer, client)

            if offline:  # only from cache
                paper_percentage = self._printer_paper_status_cache.get(printer.ipp)
            else:  # otherwise fetch from printer, or from cache if ttl is not expired
                try:
                    paper_percentage = await self._fetch_paper_status(printer, client, use_cache)
                except Exception as e:  # noqa: BLE001 # paper status is optional, the printer is still usable
                    logger.warning(e)

        return PrinterStatus(
            printer=printer,
            offline=offline,
            toner_percentage=toner_percentage,
            paper_percentage=paper_percentage,
        )

    def _fetch_toner_status(self, printer: Printer, use_cache: bool = True) -> int | None:
        # Check cache first
        cached_toner = self._printer_toner_status_cache.get(printer.cups_name)
        if cached_toner is not None and use_cache:
            logger.info(f"Using cached toner percentage for printer {printer.cups_name}")
            return cached_toner

        try:
            t1 = tm.perf_counter()
            attributes = self.server.getPrinterAttributes(printer.cups_name, requested_attributes=["marker-levels"])
            t2 = tm.perf_counter()
            logger.info(f"Printer {printer.cups_name} get attributes time: {(t2 - t1) * 1000:.0f}ms")

            marker_levels = attributes.get("marker-levels")
            if marker_levels:
                toner_percentage = marker_levels[0]
                # Cache the toner percentage
                self._printer_toner_status_cache[printer.cups_name] = toner_percentage
                return toner_percentage
        except cups.IPPError as e:
            logger.warning(e)
        return None

    async def _is_printer_offline(self, printer: Printer, client: httpx.AsyncClient) -> bool:
        try:
            response = await client.head(f"http://{printer.ipp}")
            logger.info(
                f"Printer {printer.cups_name} (HEAD http://{printer.ipp}) fetch time: {response.elapsed.total_seconds() * 1000:.0f}ms"
            )
            if response.status_code == httpx.codes.METHOD_NOT_ALLOWED:
                return False  # online
            else:
                logger.warning(f"Printer {printer.cups_name} unexpected response: {response}")
                return True
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout) as e:
            logger.warning(f"Printer {printer.cups_name} is offline: {type(e)}")
            return True

    async def _fetch_paper_status(
        self, printer: Printer, client: httpx.AsyncClient, use_cache: bool = True
    ) -> int | None:
        # Check cache first
        cache_key = printer.ipp
        cached = self._printer_paper_status_cache.get(cache_key)
        if cached is not None and use_cache:
            logger.info(f"Using cached paper percentage for printer {printer.cups_name}")
            return cached

        response = await client.get(f"http://{printer.ipp}")
        logger.info(
            f"Printer {printer.cups_name} (GET http://{printer.ipp}) fetch time: {response.elapsed.total_seconds() * 1000:.0f}ms"
        )
        if response.status_code == httpx.codes.OK:
            t1 = tm.perf_counter()
            percentage = self._parse_paper_percentage(response.text)
            t2 = tm.perf_counter()
            logger.info(f"Printer {printer.cups_name} parse time: {(t2 - t1) * 1000:.0f}ms")
            if percentage is not None:
                # Cache the result
                self._printer_paper_status_cache[cache_key] = percentage
                return percentage
        else:
            logger.warning(f"Printer {printer.cups_name} response: {response}")
        return None

    def _parse_paper_percentage(self, html: str) -> int | None:
        soup = bs4.BeautifulSoup(html, "html.parser")
        # Find "printer-input-tray"
        printer_input_tray = soup.find("font", string="printer-input-tray:")
        if printer_input_tray:
            # find previous <br>
            previous_br = printer_input_tray.find_previous("br")
            if previous_br is None:
                logger.warning("Previous_br is None")
                return None
            # find next <br>
            next_br = printer_input_tray.find_next("br")
            if next_br is None:
                logger.warning("Next_br is None")
                return None

            # get all <font> between previous_br and next_br
            font_elements = []
            for element in previous_br.find_all_next():
                if element == next_br:
                    break
                if isinstance(element, bs4.element.Tag) and element.name == "font":
                    font_elements.append(element)

            # Find Cassette tray and get its level and maxcapacity
            for font in font_elements:
                if "Cassette" in font.text:
                    # Extract level and maxcapacity using regex
                    level_match = re.search(r"level=(\d+)", font.text)
                    maxcapacity_match = re.search(r"maxcapacity=(\d+)", font.text)

                    if level_match and maxcapacity_match:
                        level = int(level_match.group(1))
                        maxcapacity = int(maxcapacity_match.group(1))

                        if maxcapacity > 0:
                            return int((level / maxcapacity) * 100)
        return None

    def print_file(self, innohassle_user_id: str, filename: str, printer: Printer, options: PrintingOptions) -> int:
        options_dict = options.model_dump(by_alias=True, exclude_none=True)
        # CUPS stores the authenticated account with the job, including across API restarts.
        options_dict["job-billing"] = innohassle_user_id
        job_id = self.server.printFile(
            printer.cups_name, self.get_tempfile_path(innohassle_user_id, filename), "job", options=options_dict
        )
        self.jobs[job_id] = innohassle_user_id
        self.remove_tempfile(innohassle_user_id, filename)
        return job_id

    def owns_job(self, innohassle_user_id: str, job_id: int) -> bool:
        return self.jobs.get(job_id) == innohassle_user_id

    def get_job_attributes(self, innohassle_user_id: str, job_id: int) -> dict | None:
        try:
            attributes = self.server.getJobAttributes(job_id)
        except cups.IPPError as error:
            if error.args[0] == cups.IPP_NOT_FOUND:
                return None
            raise
        return attributes if attributes.get("job-billing") == innohassle_user_id else None

    def get_job_status(self, job_id: int) -> JobAttributes:
        attributes = self.server.getJobAttributes(
            job_id,
            requested_attributes=[
                "job-state",
                "job-state-reasons",
                "job-state-message",
                "job-printer-state-reasons",
                "job-printer-state-message",
            ],
        )

        return JobAttributes(
            job_state=attributes["job-state"],
            job_state_reasons=JobAttributes.parse_job_state_reasons(attributes.get("job-state-reasons", "")),
            job_state_message=attributes.get("job-state-message"),
            printer_state_reasons=JobAttributes.parse_printer_state(attributes.get("job-printer-state-reasons", [])),
            printer_state_message=attributes.get("job-printer-state-message"),
        )

    def cancel_job(self, innohassle_user_id: str, job_id: int) -> bool:
        """Cancel only a job attributed to this account; unmarked jobs are not owned by API callers."""
        try:
            attributes = self.server.getJobAttributes(job_id, requested_attributes=["job-billing"])
            if attributes.get("job-billing") != innohassle_user_id:
                return False
            self.server.cancelJob(job_id, True)
        except cups.IPPError as error:
            if error.args[0] == cups.IPP_NOT_FOUND:
                return False
            raise
        return True


printing_repository: PrintingRepository = PrintingRepository()
