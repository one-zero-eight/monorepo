"""
Printers API calls of the bot through the generated `src.clients.printers` client.

Every request is made on behalf of a Telegram user and authorized with `<telegram_id>:<bot_token>`.
"""

__all__ = ["PrintersApi", "api_client"]

import io

import httpx

from src.clients.printers import (
    ApiError,
    BodyPrintActualPrint,
    BodyScanManualStartScan,
    JobAttributes,
    PreparePrintingResponse,
    Printer,
    PrintersClient,
    PrinterStatus,
    PrintingOptions,
    Scanner,
    ScannerStatus,
    ScanningOptions,
    ScanningResult,
    UploadFile,
)
from src.printers_bot.config import settings

TIMEOUT = 10.0
LONG_TIMEOUT = 5 * 60.0
"Converting documents and waiting for scans may take minutes"


class PrintersApi:
    def __init__(self, api_url: str, bot_token: str):
        self._api_url = api_url
        self._bot_token = bot_token
        self._http = httpx.AsyncClient()

    async def aclose(self) -> None:
        await self._http.aclose()

    def _client(self, telegram_id: int, timeout: float = TIMEOUT) -> PrintersClient:
        return PrintersClient(
            self._http,
            self._api_url,
            credentials={"Bearer": f"{telegram_id}:{self._bot_token}"},
            timeout=timeout,
        )

    async def prepare_document(
        self, telegram_id: int, document_name: str, document: io.BytesIO
    ) -> PreparePrintingResponse:
        file = UploadFile(content=document, filename=document_name, content_type="application/octet-stream")
        return await self._client(telegram_id, LONG_TIMEOUT).print_prepare_printing(file)

    async def begin_job(
        self, telegram_id: int, filename: str, printer_cups_name: str, printing_options: PrintingOptions
    ) -> int:
        return await self._client(telegram_id).print_actual_print(
            filename, printer_cups_name, BodyPrintActualPrint(printing_options=printing_options)
        )

    async def check_job(self, telegram_id: int, job_id: int) -> JobAttributes:
        return await self._client(telegram_id).print_job_status(job_id)

    async def cancel_job(self, telegram_id: int, job_id: int) -> None:
        await self._client(telegram_id).print_cancel_printing(job_id)

    async def cancel_not_started_job(self, telegram_id: int, document_name: str) -> None:
        await self._client(telegram_id).print_cancel_preparation(document_name)

    async def get_prepared_document(self, telegram_id: int, document_name: str) -> bytes:
        return await self._client(telegram_id, LONG_TIMEOUT).print_get_file(document_name)

    async def get_innohassle_user_id(self, telegram_id: int) -> str | None:
        try:
            return await self._client(telegram_id).user_get_current_user_id()
        except ApiError as error:
            if error.status_code == 401:
                return None
            raise

    async def get_printers_list(self, telegram_id: int) -> list[Printer]:
        return await self._client(telegram_id).print_get_printers()

    async def get_printer(self, telegram_id: int, printer_cups_name: str | None = None) -> Printer | None:
        if printer_cups_name is None:
            return None
        printers = await self.get_printers_list(telegram_id)
        for printer in printers:
            if printer.cups_name == printer_cups_name:
                return printer
        return None

    async def get_printers_status_list(self, telegram_id: int) -> list[PrinterStatus]:
        return await self._client(telegram_id).print_get_printers_status()

    async def get_printer_status(self, telegram_id: int, printer_cups_name: str | None) -> PrinterStatus:
        # An unset printer is sent as an empty name and rejected by the API as an unknown printer
        return await self._client(telegram_id).print_get_printer_status(printer_cups_name or "")

    async def get_scanners_list(self, telegram_id: int) -> list[Scanner]:
        return await self._client(telegram_id).scan_get_scanners()

    async def get_scanner(self, telegram_id: int, scanner_name: str | None = None) -> Scanner | None:
        if scanner_name is None:
            return None
        scanners = await self.get_scanners_list(telegram_id)
        for scanner in scanners:
            if scanner.name == scanner_name:
                return scanner
        return None

    async def get_scanner_status(self, telegram_id: int, scanner_name: str | None = None) -> ScannerStatus | None:
        if scanner_name is None:
            return None
        return await self._client(telegram_id).scan_get_scanner_status(scanner_name)

    async def start_manual_scan(self, telegram_id: int, scanner: Scanner, scanning_options: ScanningOptions) -> str:
        job_id = await self._client(telegram_id).scan_manual_start_scan(
            scanner.name, BodyScanManualStartScan(scanning_options=scanning_options)
        )
        if job_id is None:
            raise ValueError("The Printers API did not return a scan job ID")
        return job_id

    async def cancel_manual_scan(self, telegram_id: int, scanner: Scanner, job_id: str) -> None:
        await self._client(telegram_id).scan_manual_cancel_scan(scanner.name, job_id)

    async def wait_and_merge_manual_scan(
        self, telegram_id: int, scanner: Scanner, job_id: str, prev_filename: str | None
    ) -> ScanningResult | None:
        try:
            return await self._client(telegram_id, LONG_TIMEOUT).scan_manual_wait_and_merge(
                scanner.name, job_id, prev_filename=prev_filename or None
            )
        except ApiError as error:
            if error.status_code == 404:
                return None
            raise

    async def remove_last_page_manual_scan(self, telegram_id: int, filename: str) -> ScanningResult:
        return await self._client(telegram_id).scan_manual_remove_last_page(filename)

    async def get_scanned_file(self, telegram_id: int, filename: str) -> bytes:
        return await self._client(telegram_id).scan_get_file(filename)

    async def delete_scanned_file(self, telegram_id: int, filename: str) -> None:
        await self._client(telegram_id).scan_manual_delete_file(filename)


api_client: PrintersApi = PrintersApi(settings.api_url, settings.bot_token.get_secret_value())
