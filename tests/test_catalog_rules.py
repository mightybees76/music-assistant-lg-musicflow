"""
The limits the community catalog applies to a provider and its releases.

From "What a provider needs" in music-assistant/community-catalog (MAINTAINING.md): the
catalog's own checks are the authority; these catch a violation before a release.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "lg_musicflow"
MANIFEST = FOLDER / "manifest.json"
REQUIREMENT = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?([<>=!~]=?[^;@\s]+,?)+$"
)
DRAWING_ELEMENTS = {"svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon"}


def _manifest() -> dict[str, object]:
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_folder_is_named_after_the_domain() -> None:
    assert _manifest()["domain"] == FOLDER.name


def test_domain_format() -> None:
    assert re.fullmatch(r"[a-z][a-z0-9_]*", str(_manifest()["domain"]))


def test_manifest_limits() -> None:
    raw = MANIFEST.read_bytes()
    assert len(raw) <= 16 * 1024
    manifest = _manifest()
    assert manifest["type"] == "player"
    codeowners = manifest["codeowners"]
    assert isinstance(codeowners, list) and 1 <= len(codeowners) <= 10
    requirements = manifest.get("requirements", [])
    assert isinstance(requirements, list) and len(requirements) <= 50
    for requirement in requirements:
        assert isinstance(requirement, str) and len(requirement) <= 100
        assert REQUIREMENT.fullmatch(requirement), requirement  # no URLs, markers or options


def test_manifest_is_plain_json_without_duplicate_keys() -> None:
    def no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
        keys = [key for key, _ in pairs]
        assert len(keys) == len(set(keys)), keys
        return dict(pairs)

    json.loads(MANIFEST.read_text(encoding="utf-8"), object_pairs_hook=no_duplicates)
    text = MANIFEST.read_text(encoding="utf-8")
    assert "NaN" not in text and "Infinity" not in text


def test_icon_only_draws() -> None:
    icon = FOLDER / "icon.svg"
    assert icon.stat().st_size <= 5 * 1024
    text = icon.read_text(encoding="utf-8")
    assert "<!DOCTYPE" not in text and "<!ENTITY" not in text
    assert "\\" not in text
    for element in ET.fromstring(text).iter():
        tag = element.tag.rsplit("}", 1)[-1]
        assert tag in DRAWING_ELEMENTS, tag
        for name, value in element.attrib.items():
            assert not name.lower().startswith("on"), name
            assert "url(" not in value and "href" not in name, (name, value)


def test_strings_cover_the_setup_entries() -> None:
    strings = json.loads((FOLDER / "strings.json").read_text(encoding="utf-8"))
    from lg_musicflow.setup_flow import ENTRIES

    for entry in ENTRIES:
        assert entry.key in strings["config_entries"], entry.key


def test_provider_never_writes_into_its_own_folder() -> None:
    """The server replaces a provider folder that differs from the release."""
    source = "\n".join(path.read_text(encoding="utf-8") for path in FOLDER.glob("*.py"))
    assert "__file__" not in source
    assert "Path(__file__)" not in source
