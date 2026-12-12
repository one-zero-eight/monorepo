__all__ = ["PrintersApi", "api_client"]

import io

import httpx

from src.auth.service_to_service import ServiceToServiceAuth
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
from src.common_config import ServiceToServiceSettings
from src.inh_accounts_sdk import InNoHassleAccounts
from src.printers_bot.config import settings

TIMEOUT = 10.0
LONG_TIMEOUT = 5 * 60.0
"Converting documents and waiting for scans may take minutes"


class PrintersApi:
    def __init__(self, integration: ServiceToServiceSettings) -> None:
        self.integration = integration
        self._http: httpx.AsyncClient | None = None
        self._client: PrintersClient | None = None

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None
            self._client = None

    def start(self, accounts: InNoHassleAccounts, *, http: httpx.AsyncClient | None = None) -> None:
        auth = ServiceToServiceAuth(accounts, self.integration, audience="printers")
        self._http = http if http is not None else httpx.AsyncClient()
        self._http.auth = auth
        self._client = PrintersClient(self._http, auth.api_url, timeout=TIMEOUT)

    def client(self) -> PrintersClient:
        if self._client is None:
            raise RuntimeError("PrintersClient has not been started")
        return self._client

    async def prepare_document(
        self, telegram_id: int, document_name: str, document: io.BytesIO
    ) -> PreparePrintingResponse:
        file = UploadFile(content=document, filename=document_name, content_type="application/octet-stream")
        return await self.client().print_prepare_printing(file, x__telegram__user__id=telegram_id, timeout=LONG_TIMEOUT)

    async def begin_job(
        self, telegram_id: int, filename: str, printer_cups_name: str, printing_options: PrintingOptions
    ) -> int:
        return await self.client().print_actual_print(
            filename,
            printer_cups_name,
            body=BodyPrintActualPrint(printing_options=printing_options),
            x__telegram__user__id=telegram_id,
        )

    async def check_job(self, telegram_id: int, job_id: int) -> JobAttributes:
        return await self.client().print_job_status(job_id, x__telegram__user__id=telegram_id)

    async def cancel_job(self, telegram_id: int, job_id: int) -> None:
        await self.client().print_cancel_printing(job_id, x__telegram__user__id=telegram_id)

    async def cancel_not_started_job(self, telegram_id: int, document_name: str) -> None:
        await self.client().print_cancel_preparation(document_name, x__telegram__user__id=telegram_id)

    async def get_prepared_document(self, telegram_id: int, document_name: str) -> bytes:
        return await self.client().print_get_file(
            document_name, x__telegram__user__id=telegram_id, timeout=LONG_TIMEOUT
        )

    async def get_innohassle_user_id(self, telegram_id: int) -> str | None:
        try:
            return await self.client().user_get_current_user_id(x__telegram__user__id=telegram_id)
        except ApiError as error:
            if error.status_code in (401, 403):
                return None
            raise

    async def get_printers_list(self, telegram_id: int) -> list[Printer]:
        return await self.client().print_get_printers(x__telegram__user__id=telegram_id)

    async def get_printer(self, telegram_id: int, printer_cups_name: str | None = None) -> Printer | None:
        if printer_cups_name is None:
            return None
        printers = await self.get_printers_list(telegram_id)
        for printer in printers:
            if printer.cups_name == printer_cups_name:
                return printer
        return None

    async def get_printers_status_list(self, telegram_id: int) -> list[PrinterStatus]:
        return await self.client().print_get_printers_status(x__telegram__user__id=telegram_id)

    async def get_printer_status(self, telegram_id: int, printer_cups_name: str | None) -> PrinterStatus:
        # An unset printer is sent as an empty name and rejected by the API as an unknown printer
        return await self.client().print_get_printer_status(printer_cups_name or "", x__telegram__user__id=telegram_id)

    async def get_scanners_list(self, telegram_id: int) -> list[Scanner]:
        return await self.client().scan_get_scanners(x__telegram__user__id=telegram_id)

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
        return await self.client().scan_get_scanner_status(scanner_name, x__telegram__user__id=telegram_id)

    async def start_manual_scan(self, telegram_id: int, scanner: Scanner, scanning_options: ScanningOptions) -> str:
        job_id = await self.client().scan_manual_start_scan(
            scanner.name,
            body=BodyScanManualStartScan(scanning_options=scanning_options),
            x__telegram__user__id=telegram_id,
        )
        if job_id is None:
            raise ValueError("The Printers API did not return a scan job ID")
        return job_id

    async def cancel_manual_scan(self, telegram_id: int, scanner: Scanner, job_id: str) -> None:
        await self.client().scan_manual_cancel_scan(scanner.name, job_id, x__telegram__user__id=telegram_id)

    async def wait_and_merge_manual_scan(
        self, telegram_id: int, scanner: Scanner, job_id: str, prev_filename: str | None
    ) -> ScanningResult | None:
        try:
            return await self.client().scan_manual_wait_and_merge(
                scanner.name,
                job_id,
                prev_filename=prev_filename or None,
                x__telegram__user__id=telegram_id,
                timeout=LONG_TIMEOUT,
            )
        except ApiError as error:
            if error.status_code == 404:
                return None
            raise

    async def remove_last_page_manual_scan(self, telegram_id: int, filename: str) -> ScanningResult:
        return await self.client().scan_manual_remove_last_page(filename, x__telegram__user__id=telegram_id)

    async def get_scanned_file(self, telegram_id: int, filename: str) -> bytes:
        return await self.client().scan_get_file(filename, x__telegram__user__id=telegram_id)

    async def delete_scanned_file(self, telegram_id: int, filename: str) -> None:
        await self.client().scan_manual_delete_file(filename, x__telegram__user__id=telegram_id)


api_client: PrintersApi = PrintersApi(settings.printers_integration)
