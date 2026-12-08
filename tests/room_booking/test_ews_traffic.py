import base64
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import exchangelib
import exchangelib.errors
import pytest

from src.room_booking.modules.bmp.repository import BmpRepository
from src.room_booking.modules.bookings.ews_traffic import capture_ews_traffic, ews_traffic_tag
from tests.room_booking.test_bmp import Query, meeting, request

PASSWORD = "stand-secret-password"  # noqa: S105 — fake credential of the fake server
RESOLVE_NAMES_RESPONSE = b"""<?xml version="1.0" encoding="utf-8"?>
<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">
  <s:Header>
    <h:ServerVersionInfo xmlns:h="http://schemas.microsoft.com/exchange/services/2006/types"
      MajorVersion="15" MinorVersion="1" MajorBuildNumber="2507" MinorBuildNumber="6" Version="V2017_07_11"/>
  </s:Header>
  <s:Body>
    <m:ResolveNamesResponse xmlns:m="http://schemas.microsoft.com/exchange/services/2006/messages">
      <m:ResponseMessages>
        <m:ResolveNamesResponseMessage ResponseClass="Error">
          <m:MessageText>No results were found.</m:MessageText>
          <m:ResponseCode>ErrorNameResolutionNoResults</m:ResponseCode>
          <m:DescriptiveLinkKey>0</m:DescriptiveLinkKey>
        </m:ResolveNamesResponseMessage>
      </m:ResponseMessages>
    </m:ResolveNamesResponse>
  </s:Body>
</s:Envelope>"""
UNAUTHORIZED_PAGE = b"<html><body>401 Unauthorized</body></html>"
PARTIAL_CREATE_RESPONSE = b"""<?xml version="1.0" encoding="utf-8"?>
<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"
    xmlns:t="http://schemas.microsoft.com/exchange/services/2006/types"
    xmlns:m="http://schemas.microsoft.com/exchange/services/2006/messages">
  <s:Header><t:ServerVersionInfo MajorVersion="15" MinorVersion="1" MajorBuildNumber="2507" MinorBuildNumber="6"
       Version="V2017_07_11"/></s:Header>
  <s:Body><m:CreateItemResponse><m:ResponseMessages>
    <m:CreateItemResponseMessage ResponseClass="Success"><m:ResponseCode>NoError</m:ResponseCode>
      <m:Items><t:CalendarItem><t:ItemId Id="sent" ChangeKey="saved"/></t:CalendarItem></m:Items>
    </m:CreateItemResponseMessage>
    <m:CreateItemResponseMessage ResponseClass="Error"><m:ResponseCode>ErrorInvalidRecipients</m:ResponseCode>
      <m:MessageText>Synthetic invalid recipient</m:MessageText>
    </m:CreateItemResponseMessage>
  </m:ResponseMessages></m:CreateItemResponse></s:Body>
</s:Envelope>"""


class FakeEws:
    def __init__(self) -> None:
        self.status = 200
        self.body = RESOLVE_NAMES_RESPONSE
        self.content_type = "text/xml; charset=utf-8"


@pytest.fixture
def fake_ews() -> Iterator[tuple[FakeEws, str]]:
    state = FakeEws()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(state.status)
            self.send_header("Content-Type", state.content_type)
            self.send_header("Content-Length", str(len(state.body)))
            self.end_headers()
            self.wfile.write(state.body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 — stdlib signature
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}/EWS/Exchange.asmx"
    finally:
        server.shutdown()
        server.server_close()


def make_protocol(endpoint: str) -> exchangelib.protocol.Protocol:
    config = exchangelib.Configuration(
        service_endpoint=endpoint,
        credentials=exchangelib.Credentials("stand@example.com", PASSWORD),
        auth_type=exchangelib.BASIC,
        version=exchangelib.Version(exchangelib.version.EXCHANGE_2016),
        max_connections=1,
    )
    return exchangelib.protocol.Protocol(config=config)


def read_index(directory: Path) -> list[dict]:
    return [json.loads(line) for line in (directory / "index.jsonl").read_text().splitlines()]


def test_capture_saves_exact_request_and_response(tmp_path: Path, fake_ews: tuple[FakeEws, str]) -> None:
    _, endpoint = fake_ews
    protocol = make_protocol(endpoint)

    with capture_ews_traffic(tmp_path, "test") as directory:
        token = ews_traffic_tag.set("resolve")
        try:
            [result] = protocol.resolve_names(["nobody@example.com"])
            assert isinstance(result, exchangelib.errors.ErrorNameResolutionNoResults)
        finally:
            ews_traffic_tag.reset(token)

    [entry] = read_index(directory)
    assert entry["operation"] == "ResolveNames"
    assert entry["status_code"] == 200
    assert entry["tag"] == "resolve"
    assert entry["response_classes"] == ["Error"]
    assert entry["response_codes"] == ["ErrorNameResolutionNoResults"]
    assert entry["request_headers"]["Authorization"] == "<redacted>"
    assert b"nobody@example.com" in (directory / entry["request_file"]).read_bytes()
    assert (directory / entry["response_file"]).read_bytes() == RESOLVE_NAMES_RESPONSE
    assert directory.stat().st_mode & 0o077 == 0
    assert all(path.stat().st_mode & 0o077 == 0 for path in directory.iterdir())

    encoded = base64.b64encode(f"stand@example.com:{PASSWORD}".encode())
    for path in directory.iterdir():
        content = path.read_bytes()
        assert PASSWORD.encode() not in content
        assert encoded not in content


def test_capture_keeps_non_xml_error_responses(tmp_path: Path, fake_ews: tuple[FakeEws, str]) -> None:
    state, endpoint = fake_ews
    state.status, state.body, state.content_type = 401, UNAUTHORIZED_PAGE, "text/html"
    protocol = make_protocol(endpoint)

    with capture_ews_traffic(tmp_path, "test") as directory, pytest.raises(exchangelib.errors.UnauthorizedError):
        list(protocol.resolve_names(["nobody@example.com"]))

    entries = read_index(directory)
    assert entries
    assert entries[-1]["status_code"] == 401
    assert entries[-1]["response_codes"] == []
    assert (directory / entries[-1]["response_file"]).read_bytes() == UNAUTHORIZED_PAGE


def test_partial_create_recovers_written_items_without_resending(
    tmp_path: Path, fake_ews: tuple[FakeEws, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    state, endpoint = fake_ews
    state.body = PARTIAL_CREATE_RESPONSE
    repository = BmpRepository(endpoint, "stand@example.test", PASSWORD)
    root = exchangelib.folders.Root(account=repository.account, id="root", changekey="root-ck")
    calendar = exchangelib.folders.Calendar(root=root, id="folder", changekey="ck")
    monkeypatch.setattr(exchangelib.Account, "calendar", property(lambda _account: calendar))
    find = MagicMock(side_effect=[Query(), Query([meeting("sent", operation_id="one")])])
    monkeypatch.setattr(exchangelib.folders.Calendar, "filter", find)

    with capture_ews_traffic(tmp_path, "partial-create") as directory:
        sent, failed = repository.create([request("one"), request("two")])
    assert (sent.booking_id, sent.uid, sent.error) == ("sent", "uid-sent", None)
    assert failed.booking_id is None and "Synthetic invalid recipient" in (failed.error or "")
    assert find.call_count == 2
    [entry] = read_index(directory)
    assert entry["operation"] == "CreateItem"
    assert entry["response_codes"] == ["NoError", "ErrorInvalidRecipients"]


SERVER_BUSY_FAULT = b"""<?xml version="1.0" encoding="utf-8"?>
<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">
  <s:Body>
    <s:Fault>
      <faultcode xmlns:a="http://schemas.microsoft.com/exchange/services/2006/types">a:ErrorServerBusy</faultcode>
      <faultstring xml:lang="en-US">The server cannot service this request right now. Try again later.</faultstring>
      <detail>
        <e:ResponseCode xmlns:e="http://schemas.microsoft.com/exchange/services/2006/errors">ErrorServerBusy</e:ResponseCode>
        <e:Message xmlns:e="http://schemas.microsoft.com/exchange/services/2006/errors">Try again later.</e:Message>
        <t:MessageXml xmlns:t="http://schemas.microsoft.com/exchange/services/2006/types">
          <t:Value Name="BackOffMilliseconds">296004</t:Value>
        </t:MessageXml>
      </detail>
    </s:Fault>
  </s:Body>
</s:Envelope>"""


def test_capture_indexes_throttling_faults(tmp_path: Path, fake_ews: tuple[FakeEws, str]) -> None:
    state, endpoint = fake_ews
    state.status, state.body = 500, SERVER_BUSY_FAULT
    protocol = make_protocol(endpoint)

    with capture_ews_traffic(tmp_path, "test") as directory, pytest.raises(exchangelib.errors.ErrorServerBusy):
        list(protocol.resolve_names(["nobody@example.com"]))

    [entry] = read_index(directory)
    assert entry["status_code"] == 500
    assert entry["response_codes"] == ["ErrorServerBusy"]
    assert entry["back_off_ms"] == 296004
