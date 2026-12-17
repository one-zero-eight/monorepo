import tempfile
from io import BytesIO

from pypdf import PdfWriter

from src.printers.temp_files import temp_directory


def merge_documents(document: bytes, tempfile_f):
    """
    Append the newly scanned document to the existing PDF.
    """

    with (
        tempfile.NamedTemporaryFile(dir=temp_directory.path, suffix=".pdf", delete=False) as out_f,
        PdfWriter() as writer,
    ):
        writer.append(tempfile_f.name)
        writer.append(BytesIO(document))
        writer.write(out_f)
        return out_f
