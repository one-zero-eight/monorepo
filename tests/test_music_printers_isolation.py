"""API and bot packages share generated wire contracts, never implementation imports."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize(
    ("package", "forbidden"),
    [
        ("music_room", "music_room_bot"),
        ("music_room_bot", "music_room"),
        ("printers", "printers_bot"),
        ("printers_bot", "printers"),
    ],
)
def test_api_bot_import_isolation(package: str, forbidden: str):
    for path in (ROOT / "src" / package).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported = [node.module or ""]
                if node.module == "src":
                    imported.extend(f"src.{alias.name}" for alias in node.names)
            else:
                continue
            assert not any(name == f"src.{forbidden}" or name.startswith(f"src.{forbidden}.") for name in imported), (
                f"{path}:{node.lineno} imports {forbidden}"
            )
