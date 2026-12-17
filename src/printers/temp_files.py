"""
Temporary files of the Printers API.

Each API process keeps its prepared and scanned files in its own subdirectory of `settings.temp_dir`
and removes only that subdirectory on shutdown. Never sweep another process's directory: directory
mtime does not prove that the process is dead or that its files have expired. Crash leftovers are
removed by the operator while the service is stopped.
"""

__all__ = ["TEMPFILE_EXPIRATION", "temp_directory"]

import datetime as dtm
import shutil
import tempfile
from pathlib import Path

TEMPFILE_EXPIRATION = dtm.timedelta(hours=6)
"Prepared and scanned files are removed after this time"
PROCESS_DIRECTORY_PREFIX = "api-"


class TempDirectory:
    def __init__(self) -> None:
        self._path: Path | None = None

    def setup(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self._path = Path(tempfile.mkdtemp(dir=root, prefix=PROCESS_DIRECTORY_PREFIX))

    @property
    def path(self) -> Path:
        if self._path is None:
            raise RuntimeError("Temporary directory is not set up, call `temp_directory.setup` first")
        return self._path

    def cleanup(self) -> None:
        if self._path is not None:
            shutil.rmtree(self._path)
            self._path = None


temp_directory = TempDirectory()
