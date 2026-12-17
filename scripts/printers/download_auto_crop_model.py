"""
Download the DocAligner model for the Printers scan auto-crop and verify its SHA-256.

Usage: `uv run scripts/printers/download_auto_crop_model.py [path]`
(default path: `printers_service.auto_crop_model_path` default). printers.Dockerfile adds the same file by checksum.
"""

import argparse
import hashlib
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

MODEL_URL = "https://github.com/DocsaidLab/DocAligner/releases/download/1.1.1/fastvit_sa24_h_e_bifpn_256_fp32.onnx"
MODEL_SHA256 = "7f9f5a8935b2eb22b3ee0245d34996063f54562df390d34714af2d76928695bc"
DEFAULT_PATH = Path("models/printers/fastvit_sa24_h_e_bifpn_256_fp32.onnx")


def file_sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def download_model(target: Path) -> None:
    if target.exists():
        if file_sha256(target) != MODEL_SHA256:
            raise ValueError(f"Unexpected SHA-256 of the existing model: {target}")
        print(f"Model is already present: {target}")
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".download", delete=False) as file:
        temporary_path = Path(file.name)
    try:
        with urlopen(MODEL_URL, timeout=60) as response, temporary_path.open("wb") as file:
            while chunk := response.read(1024 * 1024):
                file.write(chunk)
        if file_sha256(temporary_path) != MODEL_SHA256:
            raise ValueError("SHA-256 mismatch of the downloaded model")
        temporary_path.chmod(0o644)
        temporary_path.replace(target)
    finally:
        temporary_path.unlink(missing_ok=True)
    print(f"Model downloaded: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args()
    try:
        download_model(args.path)
    except ValueError as error:
        print(error, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
