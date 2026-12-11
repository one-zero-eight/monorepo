"""
Auto-crop and rotate scanned PDF documents using DocAligner.

Usage: `uv run -m src.printers.modules.scanning.tools.auto_crop scan.pdf [-o out.pdf] [-d] [-m model.onnx]`
"""

__all__ = ["auto_crop_model", "autocrop_pdf_bytes"]

import argparse
import math
import sys
from pathlib import Path

import numpy as np
import pymupdf

from src.printers.config_schema import PrintersSettings
from src.printers.modules.scanning.tools.doc_aligner import DocAligner

JPEG_QUALITY = 75
"Quality of the re-encoded scanned pages"
WHITE = 255
CHUNK_ROWS = 256
"Rotated image rows computed at once, bounds the memory used by large scans"
DEFAULT_MODEL_PATH: Path = PrintersSettings.model_fields["auto_crop_model_path"].default


class AutoCropModel:
    """Model loaded once per process, by the API lifespan or the CLI."""

    def __init__(self) -> None:
        self._doc_aligner: DocAligner | None = None

    def load(self, model_path: Path) -> None:
        self._doc_aligner = DocAligner(model_path)

    @property
    def doc_aligner(self) -> DocAligner:
        if self._doc_aligner is None:
            raise RuntimeError("Auto-crop model is not loaded, call `auto_crop_model.load` first")
        return self._doc_aligner


auto_crop_model = AutoCropModel()


def rotation_matrix(center: tuple[float, float], angle_deg: float) -> np.ndarray:
    """Same as `cv2.getRotationMatrix2D(center, angle_deg, 1.0)`."""
    angle = math.radians(angle_deg)
    alpha, beta = math.cos(angle), math.sin(angle)
    cx, cy = center
    return np.array(
        [
            [alpha, beta, (1 - alpha) * cx - beta * cy],
            [-beta, alpha, beta * cx + (1 - alpha) * cy],
        ]
    )


def warp_affine_region(image: np.ndarray, matrix: np.ndarray, rows: range, cols: range) -> np.ndarray:
    """
    Region `rows`x`cols` of `cv2.warpAffine(image, matrix, ..., flags=cv2.INTER_LINEAR,
    borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))` for an RGB image,
    computed without materializing the whole canvas.
    """
    inverse_linear = np.linalg.inv(matrix[:, :2]).astype(np.float32)
    inverse_offset = (-np.linalg.inv(matrix[:, :2]) @ matrix[:, 2]).astype(np.float32)
    height, width = image.shape[:2]
    # One white pixel around the image makes out-of-image neighbours blend with the border value.
    # A fourth byte packs each pixel into one uint32, so a neighbour is gathered with a single index.
    padded = np.pad(image, ((1, 1), (1, 1), (0, 1)), constant_values=WHITE)
    pixels = np.ascontiguousarray(padded).view(np.uint32).reshape(-1)
    padded_width = width + 2
    result = np.empty((len(rows), len(cols), 3), np.uint8)
    xs = np.arange(cols.start, cols.stop, dtype=np.float32)
    for chunk_start in range(0, len(rows), CHUNK_ROWS):
        ys = np.arange(
            rows.start + chunk_start, min(rows.start + chunk_start + CHUNK_ROWS, rows.stop), dtype=np.float32
        )
        source_x = (inverse_linear[0, 0] * xs)[None, :] + (inverse_linear[0, 1] * ys + inverse_offset[0])[:, None]
        source_y = (inverse_linear[1, 0] * xs)[None, :] + (inverse_linear[1, 1] * ys + inverse_offset[1])[:, None]
        floor_x, floor_y = np.floor(source_x), np.floor(source_y)
        weight_x, weight_y = (source_x - floor_x)[..., None], (source_y - floor_y)[..., None]
        x = floor_x.astype(np.int32) + 1
        y = floor_y.astype(np.int32) + 1
        x0, x1 = np.clip(x, 0, width + 1), np.clip(x + 1, 0, width + 1)
        row0, row1 = np.clip(y, 0, height + 1) * padded_width, np.clip(y + 1, 0, height + 1) * padded_width

        def neighbour(index: np.ndarray) -> np.ndarray:
            return pixels[index].view(np.uint8).reshape(*index.shape, 4)

        top = neighbour(row0 + x0).astype(np.float32)
        top += (neighbour(row0 + x1) - top) * weight_x
        bottom = neighbour(row1 + x0).astype(np.float32)
        bottom += (neighbour(row1 + x1) - bottom) * weight_x
        top += (bottom - top) * weight_y
        result[chunk_start : chunk_start + len(ys)] = np.rint(top[..., :3]).astype(np.uint8)
    return result


def apply_perspective_transform(img_array: np.ndarray, corners: np.ndarray) -> np.ndarray:
    """
    Rotate and crop the image to straighten the document without perspective warping.
    corners: 4x2 array of corner coordinates in order [top-left, top-right, bottom-right, bottom-left]
    """
    height, width = img_array.shape[:2]

    # Calculate rotation angle from the top edge
    top_edge = corners[1] - corners[0]  # top-right - top-left
    angle_deg = math.degrees(math.atan2(top_edge[1], top_edge[0]))

    # Rotate around the center of the image
    center = (width / 2, height / 2)
    matrix = rotation_matrix(center, angle_deg)

    # Calculate bounding box of rotated image
    cos = abs(matrix[0, 0])
    sin = abs(matrix[0, 1])
    new_width = int((height * sin) + (width * cos))
    new_height = int((height * cos) + (width * sin))

    # Adjust rotation matrix for new image size
    matrix[0, 2] += (new_width / 2) - center[0]
    matrix[1, 2] += (new_height / 2) - center[1]

    # Transform corners to rotated coordinate system
    corners_homogeneous = np.hstack([corners, np.ones((4, 1))])
    rotated_corners = (matrix @ corners_homogeneous.T).T

    # Bounding box of rotated corners, with the slicing semantics of the rotated canvas
    x_min = int(np.min(rotated_corners[:, 0]))
    y_min = int(np.min(rotated_corners[:, 1]))
    x_max = int(np.max(rotated_corners[:, 0]))
    y_max = int(np.max(rotated_corners[:, 1]))
    rows = range(*slice(y_min, y_max).indices(new_height))
    cols = range(*slice(x_min, x_max).indices(new_width))

    return warp_affine_region(img_array, matrix, rows, cols)


def to_pixmap(img_array: np.ndarray) -> pymupdf.Pixmap:
    height, width = img_array.shape[:2]
    return pymupdf.Pixmap(pymupdf.csRGB, width, height, np.ascontiguousarray(img_array).tobytes(), False)


def save_debug_pages(
    debug_pdf: pymupdf.Document, img_original: np.ndarray, corners: np.ndarray | None, img_cropped: np.ndarray
) -> None:
    """Add pages showing the original, detected corners, and cropped images (1 pixel = 1 point)."""
    original = to_pixmap(img_original)
    for kind, pixmap in (("Original", original), ("Detected corners", original), ("Cropped", to_pixmap(img_cropped))):
        page = debug_pdf.new_page(width=max(pixmap.width, 1), height=max(pixmap.height, 1))
        page.insert_image(page.rect, pixmap=pixmap)
        title = kind
        if kind == "Detected corners":
            if corners is None:
                title = "Detected corners (no corners)"
            else:
                points = [pymupdf.Point(float(x), float(y)) for x, y in corners]
                page.draw_polyline(points, color=(0, 1, 0), width=7, closePath=True)
                for point in points:
                    page.draw_circle(point, 20, color=(0, 1, 0), width=7)
                    page.draw_circle(point, 35, color=(0, 1, 0), width=3)
        page.insert_text((20, 50), title, fontsize=36, color=(1, 0, 0))


def autocrop_pdf_bytes(pdf_bytes: bytes, debug: bool = False, debug_output_path: Path | None = None) -> bytes:
    """Convert each page to image, auto-crop and rotate, then rebuild a PDF."""
    doc_aligner = auto_crop_model.doc_aligner
    src = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    debug_pdf = pymupdf.open() if debug and debug_output_path else None

    dpi = 300  # default fallback

    # Create new PDF for output
    out_pdf = pymupdf.open()

    for page in src:
        page_rect = page.rect
        page_width_pp = page_rect.width
        page_height_pp = page_rect.height
        image_list = page.get_images()
        if not image_list:
            raise ValueError("No images found on page")
        # Use the first image found on the page
        xref = image_list[0][0]
        pix = pymupdf.Pixmap(src, xref)
        if pix.n - pix.alpha > 3:  # CMYK to RGB
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)

        # Get DPI from the first image on the page by comparing image size to page size
        dpi_x = (pix.width / page_width_pp) * 72 if page_width_pp > 0 else dpi
        dpi_y = (pix.height / page_height_pp) * 72 if page_height_pp > 0 else dpi
        dpi = int((dpi_x + dpi_y) / 2)  # average of x and y DPI
        img_array = np.frombuffer(pix.samples_mv, dtype=np.uint8).reshape((pix.height, pix.width, 3))

        corners = doc_aligner(img_array)  # 4x2 array: [[x,y], ...]
        img_processed = apply_perspective_transform(img_array, corners) if corners is not None else img_array

        if debug_pdf is not None:
            save_debug_pages(debug_pdf, img_array, corners, img_processed)

        # Create PDF page from processed image
        processed_height, processed_width = img_processed.shape[:2]
        jpeg = to_pixmap(img_processed).tobytes("jpeg", jpg_quality=JPEG_QUALITY)

        # Page size in points (72 DPI)
        scale = 72.0 / dpi
        new_page = out_pdf.new_page(width=processed_width * scale, height=processed_height * scale)
        new_page.insert_image(new_page.rect, stream=jpeg)

    src.close()

    if debug_pdf is not None and debug_output_path is not None:
        debug_path = debug_output_path.parent / f"{debug_output_path.stem}_debug.pdf"
        debug_pdf.save(debug_path, garbage=4, deflate=True)
        debug_pdf.close()
        print(f"Debug PDF saved: {debug_path}", flush=True)

    out = out_pdf.tobytes(garbage=4, deflate=True)
    out_pdf.close()
    return out


def image_to_pdf_bytes(image_path: Path) -> bytes:
    """Convert an image file to PDF bytes (1 pixel = 1 point)."""
    pixmap = pymupdf.Pixmap(str(image_path))
    if pixmap.alpha:
        pixmap = pymupdf.Pixmap(pixmap, 0)
    if pixmap.colorspace is None or pixmap.colorspace.n != 3:
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)

    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page(width=pixmap.width, height=pixmap.height)
    page.insert_image(page.rect, pixmap=pixmap)
    out = pdf_doc.tobytes(garbage=4, deflate=True)
    pdf_doc.close()
    return out


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Auto-crop and rotate scanned PDF documents or images using DocAligner"
    )
    parser.add_argument("input", type=Path, help="Path to input PDF file or image file")
    parser.add_argument("-o", "--output", type=Path, help="Path to output PDF file (default: input_cropped.pdf)")
    parser.add_argument("-d", "--debug", action="store_true", help="Save a debug PDF with detected corners")
    parser.add_argument("-m", "--model", type=Path, default=DEFAULT_MODEL_PATH, help="Path to the ONNX model")
    args = parser.parse_args()

    input_path: Path = args.input
    if not input_path.exists():
        print(f"Error: File not found: {input_path}", file=sys.stderr)
        sys.exit(1)

    input_ext = input_path.suffix.lower()
    if input_ext == ".pdf":
        pdf_bytes = input_path.read_bytes()
    elif input_ext in {".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".tif", ".webp"}:
        print(f"Converting image to PDF: {input_path}")
        pdf_bytes = image_to_pdf_bytes(input_path)
    else:
        print(
            f"Error: Unsupported file type: {input_ext}. Supported formats: PDF, PNG, JPG, JPEG, BMP, TIFF, TIF, WEBP",
            file=sys.stderr,
        )
        sys.exit(1)

    output_path: Path = args.output or input_path.parent / f"{input_path.stem}_cropped.pdf"
    auto_crop_model.load(args.model)
    print(f"Processing: {input_path}")
    cropped_pdf_bytes = autocrop_pdf_bytes(pdf_bytes, debug=args.debug, debug_output_path=output_path)
    output_path.write_bytes(cropped_pdf_bytes)
    print(f"Successfully created cropped PDF: {output_path}")


if __name__ == "__main__":
    main()
