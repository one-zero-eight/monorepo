import io
from pathlib import Path
from unittest.mock import Mock

import httpx
import pymupdf
import pytest
import respx
from fastapi.testclient import TestClient

from src.clients.printers import ApiError, PrintingOptions, Scanner, ScanningOptions
from src.common_config import ServiceToServiceSettings
from src.printers_bot.api_client import PrintersApi
from tests.gateway_boundary import gateway_transport
from tests.printers.conftest import ACTOR

SCANS = Path(__file__).parent / "fixtures/synthetic_scans.pdf"


def page_digests(document: pymupdf.Document) -> list[bytes]:
    return [page.get_pixmap(matrix=pymupdf.Matrix(0.1, 0.1)).digest for page in document]


def test_prepare_print_cancel_and_user_isolation(
    printers_client: TestClient, cups_server: Mock, make_internal_token, inh_accounts_mock_users, printers_bot_accounts
):
    async def scenario() -> None:
        api = PrintersApi(ServiceToServiceSettings(api_url="https://api.innohassle.ru/printers/v0"))
        api.start(
            printers_bot_accounts,
            http=httpx.AsyncClient(
                transport=gateway_transport(
                    printers_client.app,
                    "printers",
                    {"inh_svc_printers-bot-test-only": "printers/bot"},
                    inh_accounts_mock_users,
                    make_internal_token,
                )
            ),
        )
        try:
            prepared = await api.prepare_document(3001, "scan.pdf", io.BytesIO(SCANS.read_bytes()))
            assert prepared.pages == 5
            downloaded = await api.get_prepared_document(3001, prepared.filename)
            with pymupdf.open(stream=downloaded, filetype="pdf") as pdf:
                assert len(pdf) == 5
            # A different valid Accounts identity must not read another user's file.
            token = make_internal_token("printers", uid="507f1f77bcf86cd799439022", email="other@innopolis.university")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=printers_client.app)) as direct:
                forbidden = await direct.get(
                    "http://receiver/print/get_file",
                    params={"filename": prepared.filename},
                    headers={"Authorization": "Bearer " + token},
                )
            assert forbidden.status_code == 404
            assert len(await api.get_printers_list(3001)) == 1
            options = PrintingOptions(copies="2", page_ranges="1-2", number_up="2", sides="two-sided-long-edge")
            job = await api.begin_job(3001, prepared.filename, "test-printer", options)
            assert job == 42
            args, kwargs = cups_server.printFile.call_args
            assert args[0] == "test-printer"
            assert kwargs["options"] == {
                "copies": "2",
                "page-ranges": "1-2",
                "number-up": "2",
                "sides": "two-sided-long-edge",
                "job-billing": ACTOR,
            }
            assert (await api.check_job(3001, job)).job_state == 5
            await api.cancel_job(3001, job)
            cups_server.cancelJob.assert_called_once_with(42, True)
            with pytest.raises(ApiError) as deleted:
                await api.get_prepared_document(3001, prepared.filename)
            assert deleted.value.status_code == 404
            another = await api.prepare_document(3001, "scan.pdf", io.BytesIO(SCANS.read_bytes()))
            await api.cancel_not_started_job(3001, another.filename)
            with pytest.raises(ApiError):
                await api.get_prepared_document(3001, another.filename)
        finally:
            await api.aclose()

    assert printers_client.portal is not None
    printers_client.portal.call(scenario)


def test_manual_and_adf_scan_merge_remove_and_crop(
    printers_client: TestClient, make_internal_token, inh_accounts_mock_users, printers_bot_accounts
):
    async def scenario() -> None:
        api = PrintersApi(ServiceToServiceSettings(api_url="https://api.innohassle.ru/printers/v0"))
        api.start(
            printers_bot_accounts,
            http=httpx.AsyncClient(
                transport=gateway_transport(
                    printers_client.app,
                    "printers",
                    {"inh_svc_printers-bot-test-only": "printers/bot"},
                    inh_accounts_mock_users,
                    make_internal_token,
                )
            ),
        )
        scanner = Scanner(display_name="Test scanner", name="test-scanner", escl="https://scanner.test/eSCL")
        scan_bytes = SCANS.read_bytes()
        with pymupdf.open(stream=scan_bytes, filetype="pdf") as original:
            expected_pages = page_digests(original)
        try:
            with respx.mock(assert_all_called=True, assert_all_mocked=False) as equipment:
                start = equipment.post("https://scanner.test/eSCL/ScanJobs").respond(
                    201, headers={"Location": "/eSCL/ScanJobs/urn:uuid:test-job"}
                )
                equipment.get("https://scanner.test/eSCL/ScanJobs/urn:uuid:test-job/NextDocument").respond(
                    200, content=scan_bytes
                )
                equipment.delete("https://scanner.test/eSCL/ScanJobs/urn:uuid:test-job").respond(200)
                options = ScanningOptions(quality="300", crop="false", sides="false")
                job = await api.start_manual_scan(3001, scanner, options)
                assert job == "urn:uuid:test-job"
                assert b"<scan:InputSource>Platen</scan:InputSource>" in start.calls[-1].request.content
                first = await api.wait_and_merge_manual_scan(3001, scanner, job, None)
                assert first is not None and first.page_count == 5
                job = await api.start_manual_scan(3001, scanner, options)
                merged = await api.wait_and_merge_manual_scan(3001, scanner, job, first.filename)
                assert merged is not None and merged.page_count == 10
                with pymupdf.open(stream=await api.get_scanned_file(3001, merged.filename), filetype="pdf") as pdf:
                    assert page_digests(pdf) == expected_pages * 2
                reduced = await api.remove_last_page_manual_scan(3001, merged.filename)
                assert reduced.page_count == 9
                with pymupdf.open(stream=await api.get_scanned_file(3001, reduced.filename), filetype="pdf") as pdf:
                    assert page_digests(pdf) == (expected_pages * 2)[:-1]
                await api.delete_scanned_file(3001, reduced.filename)
                # Automatic feeder options use the same eSCL workflow, preserving string booleans.
                job = await api.start_manual_scan(
                    3001, scanner, ScanningOptions(input_source="Adf", crop="true", sides="true", quality="600")
                )
                assert b"<scan:InputSource>Adf</scan:InputSource>" in start.calls[-1].request.content
                assert b"<scan:Duplex>true</scan:Duplex>" in start.calls[-1].request.content
                cropped = await api.wait_and_merge_manual_scan(3001, scanner, job, None)
                assert cropped is not None and cropped.page_count == 5
                await api.delete_scanned_file(3001, cropped.filename)
                await api.cancel_manual_scan(3001, scanner, job)
        finally:
            await api.aclose()

    assert printers_client.portal is not None
    printers_client.portal.call(scenario)
