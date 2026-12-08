"""Send real exchangelib UpdateItem SOAP to a loopback fake EWS and capture the wire format."""

import argparse
import datetime as dtm
import json
import time as tm
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import exchangelib
from exchangelib.util import MNS, SOAPNS, TNS
from lxml import etree  # ty: ignore[unresolved-import]

from src.room_booking.modules.bmp.repository import BmpRepository
from src.room_booking.modules.bmp.schemas import BmpExpectedPlacement, BmpUpdateRequest
from src.room_booking.modules.bookings.ews_traffic import capture_ews_traffic
from src.room_booking.modules.bookings.recurrence import WeeklyUntilPattern, recurrence_to_xml
from src.room_booking.modules.rooms.repository import room_repository

MSK = ZoneInfo("Europe/Moscow")


def run(count: int, reports: Path, report: Path) -> None:
    seen: Counter[str] = Counter()
    field_counts: Counter[str] = Counter()
    operations: Counter[str] = Counter()
    applied: set[str] = set()
    room_a = room_repository.room_by_id["209"]
    room_b = room_repository.room_by_id["3.1"]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            request = etree.fromstring(self.rfile.read(int(self.headers["Content-Length"])))
            operation = request.find(f"{{{SOAPNS}}}Body")[0]
            name = etree.QName(operation).localname
            operations[name] += 1
            if name != "UpdateItem" or operation.get("SendMeetingInvitationsOrCancellations") != "SendToAllAndSaveCopy":
                self.send_error(400, "Only UpdateItem with invitations is allowed on the stand")
                return
            if operation.get("ConflictResolution") != "NeverOverwrite":
                self.send_error(400, "Expected a request with fresh changekeys and NeverOverwrite")
                return
            root = etree.Element(f"{{{SOAPNS}}}Envelope", nsmap={"s": SOAPNS, "m": MNS, "t": TNS})
            header = etree.SubElement(root, f"{{{SOAPNS}}}Header")
            etree.SubElement(
                header,
                f"{{{TNS}}}ServerVersionInfo",
                MajorVersion="15",
                MinorVersion="1",
                MajorBuildNumber="2507",
                MinorBuildNumber="6",
                Version="V2017_07_11",
            )
            body = etree.SubElement(root, f"{{{SOAPNS}}}Body")
            update = etree.SubElement(body, f"{{{MNS}}}UpdateItemResponse")
            messages = etree.SubElement(update, f"{{{MNS}}}ResponseMessages")
            for change in operation.iterfind(f".//{{{TNS}}}ItemChange"):
                item_id = change.find(f"{{{TNS}}}ItemId").get("Id")
                if item_id in applied:
                    self.send_error(400, "A successful update was sent a second time")
                    return
                seen[item_id] += 1
                fields = [node.get("FieldURI") for node in change.iterfind(f".//{{{TNS}}}FieldURI")]
                field_counts.update(fields)
                conflict = int(item_id.split("-")[-1]) % 17 == 0 and seen[item_id] == 1
                response = etree.SubElement(
                    messages, f"{{{MNS}}}UpdateItemResponseMessage", ResponseClass="Error" if conflict else "Success"
                )
                etree.SubElement(response, f"{{{MNS}}}ResponseCode").text = (
                    "ErrorIrresolvableConflict" if conflict else "NoError"
                )
                if not conflict:
                    applied.add(item_id)
                    items = etree.SubElement(response, f"{{{MNS}}}Items")
                    updated = etree.SubElement(items, f"{{{TNS}}}CalendarItem")
                    etree.SubElement(updated, f"{{{TNS}}}ItemId", Id=item_id, ChangeKey="saved")
            response_bytes = etree.tostring(root, encoding="UTF-8", xml_declaration=True)
            self.send_response(200)
            self.send_header("Content-Type", "text/xml; charset=utf-8")
            self.send_header("Content-Length", str(len(response_bytes)))
            self.end_headers()
            self.wfile.write(response_bytes)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 — stdlib signature
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        repository = BmpRepository(
            f"http://127.0.0.1:{server.server_port}/EWS/Exchange.asmx", "stand@example.test", "not-real"
        )
        original = {}
        requests: list[BmpUpdateRequest] = []
        for index in range(count):
            item_id = f"stand-{index + 1}"
            start = dtm.datetime(2027, 1, 1, 8, tzinfo=MSK) + dtm.timedelta(days=index % 10, minutes=index % 30)
            end = start + dtm.timedelta(minutes=30)
            pattern = None
            if index % 2 == 0:
                pattern = WeeklyUntilPattern.model_validate(
                    {
                        "weekday": start.strftime("%A").lower(),
                        "start_date": start.date(),
                        "until_date": start.date() + dtm.timedelta(weeks=3),
                    }
                )
            recurrence = pattern.to_exchangelib_recurrence() if pattern else None
            original[item_id] = (start, end, recurrence)
            requests.append(
                BmpUpdateRequest(
                    booking_id=item_id,
                    room_id=(room_a if pattern else room_b).id,
                    start=start if pattern else start + dtm.timedelta(days=1, minutes=15),
                    end=end if pattern else end + dtm.timedelta(days=1, minutes=15),
                    recurrence=pattern.model_copy(update={"until_date": pattern.until_date - dtm.timedelta(days=7)})
                    if pattern
                    else None,
                    expected=BmpExpectedPlacement(
                        room_id=room_a.id,
                        start=start,
                        end=end,
                        recurrence=recurrence_to_xml(recurrence, version=repository.account.version),
                    ),
                )
            )

        targets = {request.booking_id: request for request in requests}

        def fetch(ids: list[tuple[str, None]], **_kwargs: Any) -> list[exchangelib.CalendarItem]:
            items = []
            for item_id, _ in ids:
                start, end, recurrence = original[item_id]
                room = room_a
                if item_id in applied:
                    target = targets[item_id]
                    start, end = target.start, target.end
                    recurrence = target.recurrence.to_exchangelib_recurrence() if target.recurrence else None
                    room = room_a if target.room_id == room_a.id else room_b
                items.append(
                    exchangelib.CalendarItem(
                        account=repository.account,
                        id=item_id,
                        changekey=f"ck-{seen[item_id]}",
                        subject="Auto: local wire replay",
                        start=exchangelib.EWSDateTime.from_datetime(start),
                        end=exchangelib.EWSDateTime.from_datetime(end),
                        recurrence=recurrence,
                        categories=["Auto"],
                        resources=[
                            exchangelib.Attendee(mailbox=exchangelib.Mailbox(email_address=room.resource_email))
                        ],
                    )
                )
            return items

        repository.account.fetch = MagicMock(side_effect=fetch)
        tick = tm.monotonic()
        with capture_ews_traffic(reports, "wire-update-loopback") as capture:
            results = [
                result
                for left in range(0, len(requests), 50)
                for result in repository.update(requests[left : left + 50])
            ]
        if [result.booking_id for result in results if result.updated] != [request.booking_id for request in requests]:
            raise AssertionError(
                f"UpdateItem did not retain all item identities: {Counter(str(item.error) for item in results if not item.updated)}"
            )
        if set(operations) != {"UpdateItem"} or sum(number - 1 for number in seen.values()) != count // 17:
            raise AssertionError("Unexpected operation or retry count on the wire")
        rows = [json.loads(line) for line in (capture / "index.jsonl").read_text().splitlines()]
        if len(rows) != operations["UpdateItem"] or any(row["operation"] != "UpdateItem" for row in rows):
            raise AssertionError("The SOAP capture did not contain every UpdateItem request")
        summary = (
            f"\n- **{dtm.datetime.now(MSK):%H:%M:%S MSK}** — локальный EWS HTTP-сервер: **{count}** обновлений, "
            f"{dict(operations)}, {count // 17} конфликтов changekey и успешных повторов; идентификаторы сохранены. "
            f"Поля SOAP: `{dict(field_counts)}`. {tm.monotonic() - tick:.2f} с, сырой SOAP `{capture}/`. "
            "В боевой Exchange запросы не направлялись.\n"
        )
        print(summary.rstrip(), flush=True)
        with report.open("a", encoding="utf-8") as file:
            file.write(summary)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=332)
    parser.add_argument("--captures", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    run(args.count, args.captures, args.report)


if __name__ == "__main__":
    main()
