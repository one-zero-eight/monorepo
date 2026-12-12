from pathlib import Path
from unittest.mock import Mock

import cups
import pytest
import respx
from fastapi.testclient import TestClient

from tests.conftest_auth import MakeUserToken

SCAN_PDF = Path(__file__).parent / "fixtures/synthetic_scans.pdf"


def test_print_job_owner_is_server_assigned_and_survives_repository_restart(
    printers_client: TestClient,
    cups_server: Mock,
    make_user_token: MakeUserToken,
    monkeypatch: pytest.MonkeyPatch,
):
    from src.printers.modules.printing import routes
    from src.printers.modules.printing.repository import PrintingRepository

    owner_id = "507f1f77bcf86cd799439071"
    foreign_id = "507f1f77bcf86cd799439072"
    owner_headers = {"Authorization": f"Bearer {make_user_token(uid=owner_id, email='owner@innopolis.university')}"}
    foreign_headers = {"Authorization": f"Bearer {make_user_token(uid=foreign_id, email='other@innopolis.university')}"}
    prepared = printers_client.post(
        "/print/prepare",
        headers=owner_headers,
        files={"file": ("scan.pdf", SCAN_PDF.read_bytes(), "application/pdf")},
    )
    assert prepared.status_code == 200
    printed = printers_client.post(
        "/print/print",
        headers=owner_headers,
        params={"filename": prepared.json()["filename"], "printer_cups_name": "test-printer"},
        json={"printing_options": {"copies": "1", "job-billing": foreign_id}},
    )
    assert printed.status_code == 200
    job_id = printed.json()
    stored_options = cups_server.printFile.call_args.kwargs["options"]
    assert stored_options["job-billing"] == owner_id
    monkeypatch.setattr(cups_server.getJobAttributes, "return_value", {"job-billing": stored_options["job-billing"]})

    # Only CUPS metadata survives: a new repository must still enforce the same owner.
    restarted_repository = PrintingRepository()
    restarted_repository.server = cups_server
    monkeypatch.setattr(routes, "printing_repository", restarted_repository)
    debug = "/print/debug/getJobAttributes"
    assert printers_client.post(debug, params={"job_id": job_id}, headers=foreign_headers).status_code == 404
    own = printers_client.post(debug, params={"job_id": job_id}, headers=owner_headers)
    assert own.json()["job-billing"] == owner_id
    foreign_cancel = printers_client.post("/print/cancel", params={"job_id": job_id}, headers=foreign_headers)
    assert foreign_cancel.status_code == 404
    assert foreign_cancel.json()["detail"] == "No such job"
    cups_server.cancelJob.assert_not_called()

    own_cancel = printers_client.post("/print/cancel", params={"job_id": job_id}, headers=owner_headers)
    assert own_cancel.status_code == 200
    cups_server.cancelJob.assert_called_once_with(job_id, True)


@pytest.mark.parametrize("owner", [None, "", "another-print-user"])
def test_cancel_rejects_foreign_or_unmarked_jobs(
    printers_client: TestClient,
    cups_server: Mock,
    printers_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    owner: str | None,
):
    attributes = {"job-billing": owner} if owner is not None else {}
    monkeypatch.setattr(cups_server.getJobAttributes, "return_value", attributes)
    response = printers_client.post("/print/cancel", params={"job_id": 42}, headers=printers_headers)
    assert response.status_code == 404
    assert response.json()["detail"] == "No such job"
    cups_server.cancelJob.assert_not_called()


@pytest.mark.parametrize("operation", ["getJobAttributes", "cancelJob"])
def test_cancel_returns_404_for_missing_or_concurrently_removed_jobs(
    printers_client: TestClient,
    cups_server: Mock,
    printers_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
):
    monkeypatch.setattr(
        getattr(cups_server, operation), "side_effect", cups.IPPError(cups.IPP_NOT_FOUND, "No such job")
    )
    response = printers_client.post("/print/cancel", params={"job_id": 42}, headers=printers_headers)
    assert response.status_code == 404
    assert response.json()["detail"] == "No such job"
    if operation == "getJobAttributes":
        cups_server.cancelJob.assert_not_called()


def test_cancel_does_not_hide_cups_failures(
    printers_client: TestClient,
    cups_server: Mock,
    printers_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        cups_server.getJobAttributes, "side_effect", cups.IPPError(cups.IPP_SERVICE_UNAVAILABLE, "CUPS unavailable")
    )
    with pytest.raises(cups.IPPError):
        printers_client.post("/print/cancel", params={"job_id": 42}, headers=printers_headers)
    cups_server.cancelJob.assert_not_called()


def test_debug_scan_download_is_removed(printers_client: TestClient, printers_headers: dict[str, str]):
    with respx.mock(assert_all_mocked=True):
        response = printers_client.get(
            "/scan/debug/fetch_scanned_document",
            headers=printers_headers,
            params={"scanner_name": "test-scanner", "job_id": "urn:uuid:foreign-job"},
        )
    assert response.status_code == 404
    assert "/scan/debug/fetch_scanned_document" not in printers_client.get("/openapi.json").json()["paths"]


@pytest.mark.parametrize("endpoint", ["getPrinterAttributes", "createJob"])
def test_printer_debug_requires_admin(printers_client, user_headers, superadmin_headers, cups_server, endpoint):
    def request(headers):
        return printers_client.post(
            f"/print/debug/{endpoint}",
            headers=headers,
            params={"printer": "test", "printer_cups_name": "test"},
            files={"file_upload_file": ("test.pdf", b"%PDF-test", "application/pdf")},
        )

    operation = getattr(cups_server, endpoint)
    assert request(user_headers).status_code == 403
    operation.assert_not_called()
    operation.return_value = 42 if endpoint == "createJob" else {"printer-name": "test"}
    assert request(superadmin_headers).status_code == 200
    operation.assert_called_once()
