"""Full capture of the EWS (Outlook) traffic made through exchangelib.

exchangelib logs every POST at DEBUG level: the metadata on the ``exchangelib.util`` logger and the
exact request and response bodies on ``exchangelib.util.xml``. Both records of one POST come from the
same thread, one after the other. The capture pairs them and writes the bytes unchanged:

    <root>/<UTC time>-<label>-<pid>/
        index.jsonl                         one JSON line per POST, in order
        000001-CreateItem.request.xml       exact request body
        000001-CreateItem.response.xml      exact response body
        000002-error.txt                    a POST that failed without a response

Only the ``Authorization`` header is replaced with ``<redacted>``. Bodies contain mailbox contents,
so the directory and files are private to the current user. Use it on local test stands only.
"""

import datetime as dtm
import itertools
import json
import logging
import os
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import lxml.etree as etree  # ty: ignore[unresolved-import]
from exchangelib.util import ENS, MNS, SOAPNS, TNS, is_xml

EWS_LOGGER = "exchangelib.util"
REDACTED_HEADERS = frozenset({"authorization", "proxy-authorization"})

ews_traffic_tag: ContextVar[str | None] = ContextVar("ews_traffic_tag", default=None)
"Optional label written to each index line, e.g. which step of a scenario sent the request."


def _write_private(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(data)


def _headers(headers: Mapping[str, Any] | None) -> dict[str, str] | None:
    if headers is None:
        return None
    return {
        key: "<redacted>" if key.lower() in REDACTED_HEADERS else str(value) for key, value in dict(headers).items()
    }


def _soap_operation(request: bytes) -> str:
    body = etree.fromstring(request).find(f"{{{SOAPNS}}}Body")
    if body is None or len(body) == 0:
        return "unknown"
    return etree.QName(body[0]).localname


def _request_emails(request: bytes) -> list[str]:
    root = etree.fromstring(request)
    return list(dict.fromkeys(element.text for element in root.iter(f"{{{TNS}}}EmailAddress") if element.text))


def _response_summary(response: bytes) -> dict[str, Any]:
    """Response classes and codes of all messages, and of a SOAP fault (e.g. ErrorServerBusy when throttled)."""
    root = etree.fromstring(response)
    classes = [element.get("ResponseClass") for element in root.iter() if element.get("ResponseClass")]
    codes = [element.text or "" for element in root.iter(f"{{{MNS}}}ResponseCode", f"{{{ENS}}}ResponseCode")]
    back_off = root.find(f".//{{{TNS}}}Value[@Name='BackOffMilliseconds']")
    return {
        "response_classes": list(dict.fromkeys(classes)),
        "response_codes": list(dict.fromkeys(codes)),
        "back_off_ms": int(back_off.text) if back_off is not None and back_off.text else None,
    }


class EwsTrafficHandler(logging.Handler):
    """Writes each exchangelib POST into a capture directory. Ignores all other records."""

    def __init__(self, directory: Path) -> None:
        super().__init__(level=logging.DEBUG)
        self.directory = directory
        self._sequence = itertools.count(1)
        self._metadata: dict[int | None, Mapping[str, Any]] = {}
        index = os.open(directory / "index.jsonl", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600)
        self._index = os.fdopen(index, "w", encoding="utf-8")

    def emit(self, record: logging.LogRecord) -> None:
        args = record.args
        if isinstance(args, Mapping) and "status_code" in args:
            self._metadata[record.thread] = args
        elif isinstance(args, Mapping) and "xml_request" in args:
            self._write_exchange(record, self._metadata.pop(record.thread, {}), args)
        elif record.levelno >= logging.ERROR and record.name == EWS_LOGGER:
            self._write_failure(record)

    def _entry(self, record: logging.LogRecord, sequence: int) -> dict[str, Any]:
        return {
            "seq": sequence,
            "at": dtm.datetime.fromtimestamp(record.created, dtm.UTC).isoformat(),
            "thread": record.thread,
            "tag": ews_traffic_tag.get(),
        }

    def _append(self, entry: dict[str, Any]) -> None:
        self._index.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        self._index.flush()

    def _write_exchange(
        self, record: logging.LogRecord, metadata: Mapping[str, Any], bodies: Mapping[str, Any]
    ) -> None:
        sequence = next(self._sequence)
        request: bytes = bodies["xml_request"]
        response: bytes | str = bodies["xml_response"]
        operation = _soap_operation(request)
        stem = f"{sequence:06d}-{operation}"
        entry = self._entry(record, sequence)
        entry.update(
            {
                "operation": operation,
                "url": metadata.get("url"),
                "status_code": metadata.get("status_code"),
                "response_time": metadata.get("response_time"),
                "session_id": metadata.get("session_id"),
                "request_emails": _request_emails(request),
                "request_headers": _headers(metadata.get("request_headers")),
                "response_headers": _headers(metadata.get("response_headers")),
                "request_file": f"{stem}.request.xml",
                "response_file": None,
                "response_classes": [],
                "response_codes": [],
                "back_off_ms": None,
            }
        )
        _write_private(self.directory / f"{stem}.request.xml", request)
        if isinstance(response, bytes):
            # Non-XML answers (e.g. an HTML 401 page) are saved with the same name, but not summarized.
            entry["response_file"] = f"{stem}.response.xml"
            _write_private(self.directory / entry["response_file"], response)
            if is_xml(response):
                entry.update(_response_summary(response))
        else:
            entry["response_note"] = response
        self._append(entry)

    def _write_failure(self, record: logging.LogRecord) -> None:
        sequence = next(self._sequence)
        self._metadata.pop(record.thread, None)
        entry = self._entry(record, sequence)
        entry.update({"operation": None, "error_file": f"{sequence:06d}-error.txt"})
        _write_private(self.directory / entry["error_file"], record.getMessage().encode())
        self._append(entry)

    def close(self) -> None:
        self._index.close()
        super().close()


class _ForwardHandler(logging.Handler):
    """Keeps INFO and above from exchangelib.util visible in the regular log output."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)

    def emit(self, record: logging.LogRecord) -> None:
        logging.getLogger().handle(record)


@contextmanager
def capture_ews_traffic(root: Path, label: str) -> Generator[Path]:
    """Save every EWS request and response of this process into a new directory under `root`."""
    timestamp = dtm.datetime.now(dtm.UTC).strftime("%Y%m%dT%H%M%SZ")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = root / f"{timestamp}-{label}-{os.getpid()}"
    directory.mkdir(mode=0o700)
    logger = logging.getLogger(EWS_LOGGER)
    previous_level, previous_propagate = logger.level, logger.propagate
    capture, forward = EwsTrafficHandler(directory), _ForwardHandler()
    # DEBUG records must not reach the console; the forward handler re-emits INFO and above.
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(capture)
    logger.addHandler(forward)
    try:
        yield directory
    finally:
        logger.removeHandler(capture)
        logger.removeHandler(forward)
        logger.setLevel(previous_level)
        logger.propagate = previous_propagate
        capture.close()
