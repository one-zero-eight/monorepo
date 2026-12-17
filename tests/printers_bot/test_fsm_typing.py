"""Keep the typed FSM contract checked, including intentionally invalid programs."""

import subprocess  # noqa: S404 # invoke the project's type checker on fixed test programs
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
PREFIX = "from src.printers_bot.fsm_context import PrinterFSMContext\nasync def probe(state: PrinterFSMContext):\n"


def check_source(tmp_path: Path, source: str) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "probe.py"
    path.write_text(PREFIX + source)
    return subprocess.run(  # noqa: S603 # fixed executable/arguments, no shell or untrusted code
        [sys.executable, "-m", "ty", "check", "--project", str(ROOT), "--output-format", "concise", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_fsm_accepts_typed_reads_and_writes(tmp_path: Path):
    result = check_source(
        tmp_path,
        '    await state.set_data({"copies": "2", "crop": "false"})\n    await state.update_data(job_settings_message_id=None, number_up="2")\n    data = await state.get_data()\n    copies: str = data["copies"]\n',
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "source",
    [
        '    await state.update_data(copise="2")\n',
        "    await state.update_data(copies=2)\n",
        '    await state.update_data(number_up="3")\n',
        '    data = await state.get_data()\n    print(data["copise"])\n',
        '    data = await state.get_data()\n    copies: int = data["copies"]\n',
        '    await state.set_data({"copies": 2})\n',
    ],
)
def test_fsm_rejects_untyped_payloads(tmp_path: Path, source: str):
    result = check_source(tmp_path, source)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "probe.py:" in result.stdout
    assert "unresolved-import" not in result.stdout
