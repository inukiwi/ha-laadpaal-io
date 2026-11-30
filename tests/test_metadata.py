"""Metadata and Marketplace compliance checks."""

from __future__ import annotations

import json
from pathlib import Path
import struct
from typing import Any
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = REPO_ROOT / "custom_components" / "laadpaal_io"


def _key_shape(mapping: dict[str, Any]) -> dict[str, Any]:
    """Return nested dictionary key shapes without leaf values."""
    return {
        key: _key_shape(val) if isinstance(val, dict) else None
        for key, val in mapping.items()
    }


def _contains_placeholders(node: Any) -> bool:
    """Return True if any leaf string contains curly-brace placeholders."""
    if isinstance(node, dict):
        return any(_contains_placeholders(val) for val in node.values())
    return isinstance(node, str) and ("{" in node or "}" in node)


class TestMarketplaceMetadata(unittest.TestCase):
    """Verify repository structure, manifests, translations, and brand icons."""

    def test_hacs_json(self) -> None:
        """hacs.json must omit content_in_root and declare name and homeassistant."""
        data = json.loads((REPO_ROOT / "hacs.json").read_text(encoding="utf-8"))
        self.assertEqual(data.get("name"), "Laadpaal.io")
        self.assertNotIn("content_in_root", data)
        self.assertTrue(isinstance(data.get("homeassistant"), str))

    def test_manifest_json(self) -> None:
        """manifest.json must satisfy hassfest key ordering and Marketplace fields."""
        data = json.loads(
            (INTEGRATION_DIR / "manifest.json").read_text(encoding="utf-8")
        )
        keys = list(data.keys())
        self.assertEqual(keys[:2], ["domain", "name"])
        self.assertEqual(keys[2:], sorted(keys[2:]))
        self.assertEqual(data["domain"], INTEGRATION_DIR.name)
        for required_key in (
            "categories",
            "codeowners",
            "config_flow",
            "documentation",
            "iot_class",
            "issue_tracker",
            "version",
        ):
            self.assertIn(required_key, data)
        self.assertTrue(data["documentation"].startswith("https://github.com/"))
        self.assertTrue(data["issue_tracker"].startswith("https://github.com/"))

    def test_translations_and_strings(self) -> None:
        """strings.json and translations must match without entity placeholders."""
        strings = json.loads(
            (INTEGRATION_DIR / "strings.json").read_text(encoding="utf-8")
        )
        en = json.loads(
            (INTEGRATION_DIR / "translations" / "en.json").read_text(encoding="utf-8")
        )
        nl = json.loads(
            (INTEGRATION_DIR / "translations" / "nl.json").read_text(encoding="utf-8")
        )
        self.assertEqual(strings, en)
        self.assertEqual(_key_shape(en), _key_shape(nl))
        self.assertNotIn("state", en["entity"]["sensor"]["available_chargepoints"])
        self.assertFalse(_contains_placeholders(en["entity"]))
        self.assertFalse(_contains_placeholders(nl["entity"]))

    def test_brand_icons(self) -> None:
        """Local brand icons must be valid PNGs at 256x256 and 512x512."""
        for filename, expected_size in (
            ("icon.png", (256, 256)),
            ("icon@2x.png", (512, 512)),
        ):
            header = (INTEGRATION_DIR / "brand" / filename).read_bytes()[:24]
            self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
            width, height = struct.unpack(">II", header[16:24])
            self.assertEqual((width, height), expected_size)
