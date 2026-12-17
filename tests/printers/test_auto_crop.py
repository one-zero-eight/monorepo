import json
from pathlib import Path

import numpy as np
import pymupdf
import pytest

from src.printers.modules.scanning.tools.auto_crop import AutoCropModel, auto_crop_model, autocrop_pdf_bytes
from src.printers.modules.scanning.tools.doc_aligner import DocAligner

FIXTURES = Path(__file__).parent / "fixtures"
MODEL_PATH = Path("models/printers/fastvit_sa24_h_e_bifpn_256_fp32.onnx")


@pytest.fixture(scope="module")
def aligner() -> DocAligner:
    auto_crop_model.load(MODEL_PATH)
    return auto_crop_model.doc_aligner


def test_missing_model_has_setup_instructions(tmp_path: Path):
    with pytest.raises(FileNotFoundError, match="download_auto_crop_model"):
        AutoCropModel().load(tmp_path / "missing.onnx")


def test_synthetic_scans_match_original_docaligner(aligner: DocAligner, tmp_path: Path):
    baseline = json.loads((FIXTURES / "synthetic_scans_docaligner_1.1.1.json").read_text())
    source_bytes = (FIXTURES / "synthetic_scans.pdf").read_bytes()
    with pymupdf.open(stream=source_bytes, filetype="pdf") as source:
        for page, expected in zip(source, baseline["pages"], strict=True):
            pixmap = pymupdf.Pixmap(source, page.get_images()[0][0])
            image = np.frombuffer(pixmap.samples_mv, np.uint8).reshape(pixmap.height, pixmap.width, 3)
            corners = aligner(image)
            assert (corners is not None) == (len(expected["corners"]) == 4)
            if corners is not None:
                # Delta per axis must be below 0.1% of that image side.
                delta = np.abs(corners - np.array(expected["corners"]))
                assert np.all(delta < np.array([pixmap.width, pixmap.height]) * 0.001), delta
    result = autocrop_pdf_bytes(source_bytes, debug=True, debug_output_path=tmp_path / "cropped.pdf")
    with pymupdf.open(stream=result, filetype="pdf") as output:
        assert len(output) == len(baseline["pages"])
        for page, expected in zip(output, baseline["pages"], strict=True):
            # Fixture source DPI is 150, so one pixel equals 0.48 PDF points.
            assert page.rect.width == pytest.approx(expected["width"], abs=0.48)
            assert page.rect.height == pytest.approx(expected["height"], abs=0.48)
    with pymupdf.open(tmp_path / "cropped_debug.pdf") as debug:
        assert len(debug) == 3 * len(baseline["pages"])
        assert "Original" in debug[0].get_text()
