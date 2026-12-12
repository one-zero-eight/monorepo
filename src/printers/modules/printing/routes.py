"""Prepare documents and manage your print jobs. Cancellation checks the owner recorded in CUPS."""

import asyncio
import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, UploadFile
from fastapi.exceptions import HTTPException
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from pypdf import PdfReader
from starlette.responses import FileResponse

from src.logging_ import logger
from src.printers.config import settings
from src.printers.config_schema import Printer
from src.printers.dependencies import BotAuthDep, CurrentUserIdDep, DebugUserIdDep
from src.printers.modules.converting.repository import converting_repository
from src.printers.modules.printing.repository import printing_repository
from src.printers.modules.printing.schemas import JobAttributes, PreparePrintingResponse, PrinterStatus, PrintingOptions
from src.printers.temp_files import temp_directory

router = APIRouter(prefix="/print", tags=["Print"], route_class=AutoDeriveResponsesAPIRoute)

DEFAULT_PRINTING_OPTIONS = PrintingOptions()
PDF_RESPONSE = {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}}


@router.get("/job_status")
async def job_status(job_id: int, innohassle_user_id: CurrentUserIdDep) -> JobAttributes:
    """
    Returns the status of a job
    """
    if not printing_repository.owns_job(innohassle_user_id, job_id):
        raise HTTPException(404, "No such job")
    status = printing_repository.get_job_status(job_id)
    logger.info(f"Job {job_id} status: {status}")
    return status


@router.get(
    "/get_file", responses={200: PDF_RESPONSE, 404: {"description": "No such file"}}, response_class=FileResponse
)
def get_file(filename: str, innohassle_user_id: CurrentUserIdDep) -> FileResponse:
    if (innohassle_user_id, filename) in printing_repository.tempfiles:
        return FileResponse(
            printing_repository.get_tempfile_path(innohassle_user_id, filename),
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    else:
        raise HTTPException(404, "No such file. It was removed from our servers due to expiration")


@router.get("/get_printers")
def get_printers(_innohassle_user_id: CurrentUserIdDep) -> list[Printer]:
    return settings.printers_list


@router.get("/get_printers_status")
async def get_printers_status(_innohassle_user_id: CurrentUserIdDep) -> list[PrinterStatus]:
    result: list[PrinterStatus] = await asyncio.gather(
        *(printing_repository.get_printer_status(printer) for printer in settings.printers_list)
    )

    for status in result:
        logger.info(f"Status {status}")
    return result


@router.get("/get_printer_status")
async def get_printer_status(printer_cups_name: str, _innohassle_user_id: CurrentUserIdDep) -> PrinterStatus:
    printer = printing_repository.get_printer(printer_cups_name)
    if not printer:
        raise HTTPException(400, "No such printer")
    status = await printing_repository.get_printer_status(printer)
    logger.info(f"Printer {printer.cups_name} status: {status}")
    return status


@router.post("/prepare", responses={400: {"description": "Unsupported format"}})
async def prepare_printing(file: UploadFile, innohassle_user_id: CurrentUserIdDep) -> PreparePrintingResponse:
    """
    Convert a file to PDF and return the path to the converted file
    """

    if not file.size:
        raise HTTPException(400, "Empty file")
    if not file.filename:
        raise HTTPException(400, "No filename")
    ext = file.filename[file.filename.rfind(".") :].lower()
    if ext == ".pdf":
        # Kept open until the job is printed or expires, see printing_repository.store_tempfile
        f = tempfile.NamedTemporaryFile(dir=temp_directory.path, suffix=".pdf")  # noqa: SIM115
        f.write(await file.read())
        printing_repository.store_tempfile(innohassle_user_id, f)
        return PreparePrintingResponse(filename=Path(f.name).name, pages=len(PdfReader(f).pages))
    elif ext in [".doc", ".docx", ".png", ".txt", ".jpg", ".jpeg", ".md", ".bmp", ".xlsx", ".xls", ".odt", ".ods"]:
        with (
            tempfile.NamedTemporaryFile(dir=temp_directory.path, suffix=ext) as in_f,
            tempfile.NamedTemporaryFile(dir=temp_directory.path, suffix=".pdf", delete=False) as out_f,
        ):
            in_f.write(await file.read())
            in_f.flush()
            # Run conversion in a background thread
            await asyncio.to_thread(converting_repository.any2pdf, in_f.name, out_f.name)
            in_f.close()
            printing_repository.store_tempfile(innohassle_user_id, out_f)
            return PreparePrintingResponse(filename=Path(out_f.name).name, pages=len(PdfReader(out_f).pages))
    else:
        raise HTTPException(400, f"no support of the {ext} format")


@router.post("/print", responses={404: {"description": "No such file"}, 400: {"description": "No such printer"}})
async def actual_print(
    filename: str,
    printer_cups_name: str,
    innohassle_user_id: CurrentUserIdDep,
    auth: BotAuthDep,
    printing_options: Annotated[PrintingOptions, Body(embed=True)] = DEFAULT_PRINTING_OPTIONS,
) -> int:
    """
    Returns job identifier
    """
    logger.info(f"Printing options: {printing_options}")

    if (innohassle_user_id, filename) in printing_repository.tempfiles:
        printer = printing_repository.get_printer(printer_cups_name)
        if not printer:
            raise HTTPException(400, "No such printer")
        job_id = printing_repository.print_file(innohassle_user_id, filename, printer, printing_options)
        auth.audit_target("printers.print", {"job_id": job_id, "printer": printer.cups_name})
        logger.info(f"Job {job_id} has started")
        return job_id
    else:
        raise HTTPException(404, "No such file. It was removed from our servers due to expiration")


@router.post("/cancel", responses={404: {"description": "No such job"}})
async def cancel_printing(job_id: int, innohassle_user_id: CurrentUserIdDep, auth: BotAuthDep) -> None:
    """Cancel a job submitted by the current account; missing, foreign, and unmarked jobs return 404."""
    if not printing_repository.cancel_job(innohassle_user_id, job_id):
        raise HTTPException(404, "No such job")
    logger.info(f"Job {job_id} cancelled")
    auth.audit_target("printers.cancel-print", {"job_id": job_id})


@router.post("/cancel_preparation", responses={404: {"description": "No such file"}})
async def cancel_preparation(filename: str, innohassle_user_id: CurrentUserIdDep) -> None:
    if not printing_repository.remove_tempfile(innohassle_user_id, filename):
        raise HTTPException(404, "No such file. It was removed from our servers due to expiration")


@router.post("/debug/getPrinterAttributes")
async def get_printer_attributes(
    _innohassle_user_id: DebugUserIdDep,
    printer_cups_name: str,
) -> dict[str, Any]:
    cups_server = printing_repository.server
    return cups_server.getPrinterAttributes(printer_cups_name)


@router.post("/debug/createJob")
async def create_job(
    innohassle_user_id: DebugUserIdDep,
    printer: str,
    file_upload_file: UploadFile,
) -> int:
    cups_server = printing_repository.server
    with tempfile.NamedTemporaryFile(dir=temp_directory.path, suffix=".pdf") as f:
        f.write(await file_upload_file.read())
        f.flush()
        job_id = cups_server.createJob(printer, f.name, {"job-billing": innohassle_user_id})
        logger.info(f"Job {job_id} has started")
        return job_id


@router.post("/debug/getJobAttributes")
async def get_job_attributes(
    _innohassle_user_id: DebugUserIdDep,
    job_id: int,
) -> dict[str, Any]:
    cups_server = printing_repository.server
    return cups_server.getJobAttributes(job_id)
