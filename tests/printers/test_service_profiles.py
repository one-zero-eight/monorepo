"""Signed Printers B6 selection and actual file/CUPS/eSCL ownership contracts."""

import asyncio
import io
import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import SecretStr

from scripts.service_openapi import select_service_operations
from src.clients.printers import PrintingOptions, Scanner, ScanningOptions, TransportError
from src.common_config import ServiceToServiceSettings
from src.printers_bot.api_client import PrintersApi
from tests.auth_contract import service_scopes
from tests.printers.conftest import ACTOR, OTHER

SCANS = Path(__file__).parent / "fixtures/synthetic_scans.pdf"
BOT_OPERATIONS = {
    ("get", "/users/my_id"),
    ("get", "/print/get_printers"),
    ("get", "/print/get_printers_status"),
    ("get", "/print/get_printer_status"),
    ("get", "/print/get_file"),
    ("get", "/print/job_status"),
    ("post", "/print/prepare"),
    ("post", "/print/print"),
    ("post", "/print/cancel"),
    ("post", "/print/cancel_preparation"),
    ("get", "/scan/get_scanners"),
    ("get", "/scan/get_file"),
    ("post", "/scan/manual/start_scan"),
    ("post", "/scan/manual/cancel_scan"),
    ("post", "/scan/manual/wait_and_merge"),
    ("post", "/scan/manual/remove_last_page"),
    ("post", "/scan/manual/delete_file"),
    ("get", "/scan/debug/get_scanner_status"),
}
DEBUG_OPERATIONS = {
    ("post", "/print/debug/getPrinterAttributes"),
    ("post", "/print/debug/createJob"),
    ("post", "/print/debug/getJobAttributes"),
    ("get", "/scan/debug/get_scanner_capabilities"),
    ("get", "/scan/debug/get_scanners_status"),
    ("post", "/scan/debug/scan_one_page"),
    ("post", "/scan/debug/start_scan"),
}


def credentials(make_service_token, scope="printers/bot", actor=ACTOR):
    return {"Authorization": f"Bearer {make_service_token(scope, actor=actor)}"}


@pytest.mark.parametrize("method,path", sorted(BOT_OPERATIONS))
@pytest.mark.parametrize("scope", ["users", "printers", "printers/s2s", "printers/ai-tools", "music-room/bot"])
def test_only_registered_exact_bot_profile_on_all_b6_operations(
    printers_client, make_service_token, method, path, scope
):
    assert printers_client.request(
        method, path, headers=credentials(make_service_token, scope), json={}
    ).status_code == (403 if scope.startswith("printers/") and ":" not in scope else 401)


@pytest.mark.parametrize(
    "scope,actor,status",
    [
        ("printers/bot", None, 403),
        ("printers/bot:me", None, 401),
    ],
)
def test_exact_signed_actor_selection(printers_client, make_service_token, scope, actor, status):
    assert (
        printers_client.get("/users/my_id", headers=credentials(make_service_token, scope, actor)).status_code == status
    )


@pytest.mark.parametrize("method,path", sorted(DEBUG_OPERATIONS))
def test_debug_operations_are_user_only_and_never_implicitly_bot(printers_client, make_service_token, method, path):
    assert printers_client.request(method, path, headers=credentials(make_service_token), json={}).status_code == 403


def test_expiration_identity_conflicts_user_overrides_and_telegram_bounds(
    printers_client, make_service_token, make_user_token
):
    path = "/users/my_id"
    expired = {
        "Authorization": f"Bearer {make_service_token('printers/bot', expires_in_seconds=-1)}",
        "X-Innohassle-User-Id": ACTOR,
    }
    assert printers_client.get(path, headers=expired).status_code == 401
    signed = credentials(make_service_token)
    assert printers_client.get(path, headers={**signed, "X-Telegram-User-Id": "3002"}).json() == ACTOR
    assert printers_client.get(path, headers=credentials(make_service_token, actor="wrong-id")).status_code == 401
    user = {
        "Authorization": "Bearer " + make_user_token(ACTOR, "printer-3001@innopolis.university"),
        "X-Innohassle-User-Id": OTHER,
    }
    assert printers_client.get(path, headers=user).json() == ACTOR
    assert printers_client.get(path, headers=credentials(make_service_token, actor=None)).status_code == 403


def test_print_files_and_jobs_reject_foreign_actor_before_side_effects(
    printers_client, cups_server, make_service_token, caplog
):
    own = credentials(make_service_token)
    foreign = credentials(make_service_token, actor=OTHER)
    uploaded = printers_client.post(
        "/print/prepare", headers=own, files={"file": ("scan.pdf", SCANS.read_bytes(), "application/pdf")}
    )
    assert uploaded.status_code == 200
    filename = uploaded.json()["filename"]
    assert printers_client.get("/print/get_file", headers=foreign, params={"filename": filename}).status_code == 404
    assert (
        printers_client.post("/print/cancel_preparation", headers=foreign, params={"filename": filename}).status_code
        == 404
    )
    params = {"filename": filename, "printer_cups_name": "test-printer"}
    assert printers_client.post("/print/print", headers=foreign, params=params, json={}).status_code == 404
    cups_server.printFile.assert_not_called()
    printed = printers_client.post(
        "/print/print", headers=own, params=params, json={"printing_options": {"copies": "2"}}
    )
    assert printed.status_code == 200
    job = printed.json()
    for path in ("/print/job_status", "/print/cancel"):
        method = "get" if "status" in path else "post"
        assert printers_client.request(method, path, headers=foreign, params={"job_id": job}).status_code == 404
    cups_server.getJobAttributes.assert_called_once_with(job, requested_attributes=["job-billing"])
    cups_server.cancelJob.assert_not_called()
    assert printers_client.get("/print/job_status", headers=own, params={"job_id": job}).status_code == 200
    assert printers_client.post("/print/cancel", headers=own, params={"job_id": job}).status_code == 200
    cups_server.cancelJob.assert_called_once_with(job, True)
    assert '"operation": "/print/print"' in caplog.text
    assert f'"act_sub": "{ACTOR}"' in caplog.text
    assert own["Authorization"] not in caplog.text


def test_scan_job_ownership_checks_actor_scanner_and_previous_file_before_equipment(
    printers_client, make_service_token, monkeypatch
):
    from src.printers.config import settings

    own = credentials(make_service_token)
    foreign = credentials(make_service_token, actor=OTHER)
    other_scanner = settings.scanners_list[0].model_copy(
        update={"name": "second-scanner", "escl": "https://second.test/eSCL"}
    )
    monkeypatch.setattr(settings, "scanners_list", [*settings.scanners_list, other_scanner])
    with respx.mock(assert_all_called=False, assert_all_mocked=False) as equipment:
        equipment.post("https://scanner.test/eSCL/ScanJobs").respond(
            201, headers={"Location": "/eSCL/ScanJobs/urn:uuid:owned"}
        )
        fetch = equipment.get("https://scanner.test/eSCL/ScanJobs/urn:uuid:owned/NextDocument").respond(
            200, content=SCANS.read_bytes()
        )
        delete = equipment.delete("https://scanner.test/eSCL/ScanJobs/urn:uuid:owned").respond(200)
        start = printers_client.post(
            "/scan/manual/start_scan",
            headers=own,
            params={"scanner_name": "test-scanner"},
            json={"scanning_options": {"crop": "false"}},
        )
        assert start.status_code == 200
        params = {"scanner_name": "test-scanner", "job_id": start.json()}
        for path in ("/scan/manual/wait_and_merge", "/scan/manual/cancel_scan"):
            assert printers_client.post(path, headers=foreign, params=params).status_code == 404
            assert (
                printers_client.post(path, headers=own, params={**params, "scanner_name": "second-scanner"}).status_code
                == 404
            )
        assert fetch.call_count == delete.call_count == 0
        assert (
            printers_client.post(
                "/scan/manual/wait_and_merge", headers=own, params={**params, "prev_filename": "foreign.pdf"}
            ).status_code
            == 404
        )
        assert fetch.call_count == 0
        result = printers_client.post("/scan/manual/wait_and_merge", headers=own, params=params)
        assert result.status_code == 200
        filename = result.json()["filename"]
        assert fetch.call_count == delete.call_count == 1
        assert printers_client.post("/scan/manual/wait_and_merge", headers=own, params=params).status_code == 404
        for method, path in (
            ("get", "/scan/get_file"),
            ("post", "/scan/manual/remove_last_page"),
            ("post", "/scan/manual/delete_file"),
        ):
            assert (
                printers_client.request(method, path, headers=foreign, params={"filename": filename}).status_code == 404
            )
        assert printers_client.get("/scan/get_file", headers=own, params={"filename": filename}).status_code == 200
        # Existing FSM calls cancel after successful fetch; own cleanup remains authorized.
        assert printers_client.post("/scan/manual/cancel_scan", headers=own, params=params).status_code == 200
        assert (
            printers_client.post("/scan/manual/delete_file", headers=own, params={"filename": filename}).status_code
            == 200
        )


def test_same_scan_job_uuid_on_different_scanners_keeps_independent_options(
    printers_client, make_service_token, monkeypatch
):
    from src.printers.config import settings

    own = credentials(make_service_token)
    second = settings.scanners_list[0].model_copy(update={"name": "second-scanner", "escl": "https://second.test/eSCL"})
    monkeypatch.setattr(settings, "scanners_list", [*settings.scanners_list, second])
    scan_bytes = SCANS.read_bytes()
    with respx.mock(assert_all_called=True, assert_all_mocked=False) as equipment:
        for host in ("scanner", "second"):
            equipment.post(f"https://{host}.test/eSCL/ScanJobs").respond(
                201, headers={"Location": "/eSCL/ScanJobs/urn:uuid:same"}
            )
            equipment.get(f"https://{host}.test/eSCL/ScanJobs/urn:uuid:same/NextDocument").respond(
                200, content=scan_bytes
            )
            equipment.delete(f"https://{host}.test/eSCL/ScanJobs/urn:uuid:same").respond(200)
        for scanner, crop in (("test-scanner", "false"), ("second-scanner", "true")):
            assert (
                printers_client.post(
                    "/scan/manual/start_scan",
                    headers=own,
                    params={"scanner_name": scanner},
                    json={"scanning_options": {"crop": crop}},
                ).status_code
                == 200
            )
        for scanner, cropped in (("test-scanner", False), ("second-scanner", True)):
            result = printers_client.post(
                "/scan/manual/wait_and_merge", headers=own, params={"scanner_name": scanner, "job_id": "urn:uuid:same"}
            )
            assert result.status_code == 200
            downloaded = printers_client.get(
                "/scan/get_file", headers=own, params={"filename": result.json()["filename"]}
            )
            assert (downloaded.content != scan_bytes) is cropped


def test_exact_metadata_and_generated_subset_has_no_s2s_ai_or_extra_debug(printers_client):
    from src.clients.printers import PrintersClient

    schema = printers_client.app.openapi()
    marked = {
        (method, path)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and service_scopes(operation) == ["printers/bot"]
    }
    assert marked == BOT_OPERATIONS
    selected = select_service_operations("printers", printers_client.app)
    assert {
        (method, path) for path, item in selected["paths"].items() for method in item if method in {"get", "post"}
    } == BOT_OPERATIONS
    assert not hasattr(PrintersClient, "print_create_job")
    assert not hasattr(PrintersClient, "scan_scan_one_page")
    assert not hasattr(PrintersClient, "scan_get_scanners_status")


@pytest.mark.asyncio
async def test_bot_transport_process_credential_actor_concurrency_bodies_and_long_binary_timeouts(caller_accounts):
    caller_accounts.api_key = SecretStr("inh_svc_test-process-token")
    captured = []

    def boundary(request):
        captured.append(request)
        if request.url.path == "/print/prepare":
            return httpx.Response(200, json={"filename": "prepared.pdf", "pages": 5})
        if request.url.path.endswith("get_file"):
            return httpx.Response(200, content=b"%PDF-test", headers={"Content-Type": "application/pdf"})
        if request.url.path == "/print/print":
            return httpx.Response(200, json=42)
        if request.url.path.endswith("start_scan"):
            return httpx.Response(200, json="urn:uuid:test")
        return httpx.Response(200, json=[])

    api = PrintersApi(ServiceToServiceSettings(api_url="https://api.innohassle.ru"))
    http = httpx.AsyncClient(transport=httpx.MockTransport(boundary))
    api.start(caller_accounts, http=http)
    try:
        await asyncio.gather(api.get_printers_list(3001), api.get_printers_list(3002))
        await api.prepare_document(3001, "input.pdf", io.BytesIO(b"%PDF-test"))
        await api.get_prepared_document(3001, "prepared.pdf")
        await api.begin_job(3001, "prepared.pdf", "test", PrintingOptions(copies="2"))
        await api.start_manual_scan(
            3002, Scanner(name="scan", display_name="Scan", escl="https://scanner.test"), ScanningOptions(crop="true")
        )
        assert all(r.headers["Authorization"] == "Bearer inh_svc_test-process-token" for r in captured)
        assert {r.headers["X-Telegram-User-Id"] for r in captured[:2]} == {"3001", "3002"}
        assert "Authorization" not in http.headers and "X-Telegram-User-Id" not in http.headers
        assert captured[2].headers["Content-Type"].startswith("multipart/form-data;")
        assert b'filename="input.pdf"' in captured[2].content
        assert all(r.extensions["timeout"]["read"] == 300 for r in captured[2:4])
        assert captured[4].extensions["timeout"]["read"] == 10
        assert json.loads(captured[4].content)["printing_options"]["copies"] == "2"
        assert json.loads(captured[5].content)["scanning_options"]["crop"] == "true"
        assert captured[5].headers["X-Telegram-User-Id"] == "3002"
    finally:
        await api.aclose()


@pytest.mark.asyncio
async def test_uncertain_print_mutation_is_not_resent(caller_accounts):
    captured = []

    def boundary(request):
        captured.append(request)
        raise httpx.ReadTimeout("Unknown print outcome", request=request)

    api = PrintersApi(ServiceToServiceSettings(api_url="https://api.innohassle.ru"))
    http = httpx.AsyncClient(transport=httpx.MockTransport(boundary))
    api.start(caller_accounts, http=http)
    try:
        with pytest.raises(TransportError, match="Unknown print outcome"):
            await api.begin_job(3001, "prepared.pdf", "test", PrintingOptions())
        assert len(captured) == 1
    finally:
        await api.aclose()
