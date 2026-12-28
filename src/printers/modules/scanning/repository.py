import asyncio
import os
import pathlib
from asyncio import Task
from tempfile import _TemporaryFileWrapper

import httpx
from cachetools import TTLCache

from src.logging_ import logger
from src.printers.config import settings
from src.printers.config_schema import Scanner
from src.printers.modules.scanning.schemas import ScannerStatus, ScanningOptions
from src.printers.temp_files import TEMPFILE_EXPIRATION

SCAN_OPTIONS_TEMPLATE = """
<?xml version="1.0" encoding="UTF-8"?>
<scan:ScanSettings xmlns:pwg="http://www.pwg.org/schemas/2010/12/sm"
                   xmlns:scan="http://schemas.hp.com/imaging/escl/2011/05/03">
    <pwg:Version>2.63</pwg:Version>
    <pwg:ScanRegions>
        <pwg:ScanRegion>
            <pwg:Height>4205</pwg:Height>
            <pwg:Width>2551</pwg:Width>
            <pwg:XOffset>0</pwg:XOffset>
            <pwg:YOffset>0</pwg:YOffset>
        </pwg:ScanRegion>
    </pwg:ScanRegions>
    <scan:InputSource>{input_source}</scan:InputSource>
    <scan:Duplex>{sides}</scan:Duplex>
    <scan:AdfOption>Duplex</scan:AdfOption>
    <scan:EdgeAutoDetection>true</scan:EdgeAutoDetection>
    <scan:ColorMode>RGB24</scan:ColorMode>
    <scan:XResolution>{quality}</scan:XResolution>
    <scan:YResolution>{quality}</scan:YResolution>
    <pwg:DocumentFormat>application/pdf</pwg:DocumentFormat>
</scan:ScanSettings>
"""


class ScanningRepository:
    def __init__(self):
        self.tempfiles: dict[tuple[str, str], tuple[_TemporaryFileWrapper[bytes], Task[None]]] = {}
        self.job_options: dict[tuple[str, str, str], tuple[ScanningOptions, Task[None]]] = {}
        self.tempfile_expiration_time = TEMPFILE_EXPIRATION.total_seconds()
        self.jobs = TTLCache(maxsize=10_000, ttl=self.tempfile_expiration_time)

    async def close(self) -> None:
        """Cancel expiry tasks and release files/options before the process directory is removed."""
        tasks = [task for _, task in self.tempfiles.values()] + [task for _, task in self.job_options.values()]
        for user_id, filename in list(self.tempfiles):
            self.remove_tempfile(user_id, filename)
        for user_id, scanner_name, job_id in list(self.job_options):
            self.retrieve_job_options(user_id, scanner_name, job_id)
        await asyncio.gather(*tasks, return_exceptions=True)
        self.jobs.clear()

    def get_tempfile_path(self, innohassle_user_id, filename):
        return self.tempfiles[(innohassle_user_id, filename)][0].name

    def owns_job(self, innohassle_user_id: str, scanner_name: str, job_id: str) -> bool:
        return self.jobs.get((scanner_name, job_id)) == innohassle_user_id

    def store_job_options(
        self, innohassle_user_id: str, job_id: str, scanning_options: ScanningOptions, scanner_name: str
    ):
        self.jobs[(scanner_name, job_id)] = innohassle_user_id
        self.job_options[(innohassle_user_id, scanner_name, job_id)] = (
            scanning_options,
            asyncio.create_task(self.wait_for_job_expiration(innohassle_user_id, scanner_name, job_id)),
        )

    async def wait_for_job_expiration(self, innohassle_user_id: str, scanner_name: str, job_id: str):
        await asyncio.sleep(self.tempfile_expiration_time)
        self.retrieve_job_options(innohassle_user_id, scanner_name, job_id, expired=True)

    def retrieve_job_options(self, innohassle_user_id: str, scanner_name: str, job_id: str, expired=False):
        key = (innohassle_user_id, scanner_name, job_id)
        if key in self.job_options:
            if not expired:
                self.job_options[key][1].cancel()
            job_options = self.job_options[key][0]
            del self.job_options[key]
            return job_options

    def store_tempfile(self, innohassle_user_id: str, f: _TemporaryFileWrapper):
        self.tempfiles[(innohassle_user_id, pathlib.Path(f.name).name)] = (
            f,
            asyncio.create_task(self.wait_for_tempfile_expiration(innohassle_user_id, f)),
        )

    async def wait_for_tempfile_expiration(self, innohassle_user_id: str, f: _TemporaryFileWrapper):
        await asyncio.sleep(self.tempfile_expiration_time)
        self.remove_tempfile(innohassle_user_id, pathlib.Path(f.name).name, expired=True)

    def retrieve_tempfile(self, innohassle_user_id: str, filename: str):
        return self.tempfiles[(innohassle_user_id, filename)][0]

    def remove_tempfile(self, innohassle_user_id: str, filename: str, expired=False):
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

    def get_scanner(self, scanner_name: str) -> Scanner | None:
        for elem in settings.scanners_list:
            if elem.name == scanner_name:
                return elem
        return None

    async def get_scanner_capabilities(self, scanner: Scanner):
        async with httpx.AsyncClient(verify=False) as client:
            response = await client.get(f"{scanner.escl}/ScannerCapabilities")
            response.raise_for_status()
            return response.text  # XML document

    async def get_scanner_status(self, scanner: Scanner) -> ScannerStatus:
        async with httpx.AsyncClient(verify=False) as client:
            offline = await self._is_scanner_offline(scanner, client)

        return ScannerStatus(scanner=scanner, offline=offline)

    async def _is_scanner_offline(self, scanner: Scanner, client: httpx.AsyncClient) -> bool:
        try:
            response = await client.head(f"{scanner.escl}/ScannerStatus")
            logger.info(
                f"Scanner {scanner.name} (HEAD {scanner.escl}/ScannerStatus) fetch time: "
                f"{response.elapsed.total_seconds() * 1000:.0f}ms"
            )
            if response.status_code == httpx.codes.OK:
                return False  # online
            else:
                logger.warning(f"Scanner {scanner.name} unexpected response: {response}")
                return True
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout) as e:
            logger.warning(f"Scanner {scanner.name} is offline: {type(e)}")
            return True

    async def scan_one_page_debug(self, scanner: Scanner, options: ScanningOptions) -> bytes | None:
        """Scan using eSCL and return document as PDF bytes"""
        try:
            job_id = await self.start_scan_one(scanner, options)
            logger.info(f"Scanner {scanner.name} scanning: {job_id}")
            if not job_id:
                return None
            document = await self.fetch_scanned_document(scanner, job_id)
            await self.delete_printer_scan_job(scanner, job_id)
        except httpx.HTTPError as e:
            logger.info(f"Scanner {scanner.name} error: {e}")
            raise

        return document

    async def start_scan_one(self, scanner: Scanner, options: ScanningOptions) -> str | None:
        """Start scan and return document url which should be checked for file existence"""
        async with httpx.AsyncClient(verify=False) as client:
            response = await client.post(
                url=f"{scanner.escl}/ScanJobs",
                headers={"Content-Type": "application/xml"},
                content=SCAN_OPTIONS_TEMPLATE.format(
                    sides=options.sides, quality=options.quality, input_source=options.input_source
                ),
            )
            if response.status_code == 503:
                logger.info(f"Scanner {scanner.name} status code 503 (scanner is busy)")
                return None
            response.raise_for_status()

            document_url = response.headers.get("Location")
            if not document_url:
                logger.warning(f"Scanner {scanner.name} returned None document url")
                return None

            return document_url[document_url.index("urn:uuid:") :]

    async def fetch_scan_one(self, scanner: Scanner, job_id: str) -> bytes | None:
        try:
            document = await self.fetch_scanned_document(scanner, job_id)
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (404, 410):
                return None
            raise
        await self.delete_printer_scan_job(scanner, job_id)
        return document

    async def fetch_scanned_document(self, scanner: Scanner, job_id: str) -> bytes:
        async with httpx.AsyncClient(verify=False, timeout=httpx.Timeout(None)) as client:
            logger.info(f"Scanner {scanner.name} fetching document {job_id}")
            response = await client.get(f"{scanner.escl}/ScanJobs/{job_id}/NextDocument")
            response.raise_for_status()
            return response.content  # PDF bytes

    async def delete_printer_scan_job(self, scanner: Scanner, job_id: str) -> None:
        """Delete the document from the printer via its url"""
        try:
            async with httpx.AsyncClient(verify=False) as client:
                logger.info(f"Scanner {scanner.name} deleting document {job_id}")
                response = await client.delete(f"{scanner.escl}/ScanJobs/{job_id}")
                response.raise_for_status()
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 410:
                return
            raise


scanning_repository = ScanningRepository()
