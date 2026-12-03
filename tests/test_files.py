"""Static provider checks that do not require Music Assistant imports."""
from __future__ import annotations
import json
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_manifest() -> None:
    manifest = json.loads((ROOT / "lg_musicflow" / "manifest.json").read_text())
    assert manifest["domain"] == "lg_musicflow"
    assert manifest["type"] == "player"
    assert all("http" not in requirement for requirement in manifest["requirements"])


def test_required_files() -> None:
    for name in ("__init__.py", "provider.py", "player.py", "client.py", "stream.py", "manifest.json", "strings.json"):
        assert (ROOT / "lg_musicflow" / name).is_file()
