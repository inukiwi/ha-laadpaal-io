"""Unit tests for the DOT-NL API parsing and coordinate helpers."""

from __future__ import annotations

import importlib
from pathlib import Path
import sys
import types
from typing import Any
import unittest
import warnings

REPO_ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = REPO_ROOT / "custom_components" / "laadpaal_io"


def _ensure_stub_module(name: str, is_pkg: bool = False) -> types.ModuleType:
    """Create and register a lightweight stub module if not already present."""
    if name in sys.modules:
        return sys.modules[name]
    mod = types.ModuleType(name)
    if is_pkg:
        mod.__path__ = []
    sys.modules[name] = mod
    return mod


def _load_api_module() -> types.ModuleType:
    """Load custom_components.laadpaal_io.api without requiring Home Assistant."""
    if not hasattr(warnings, "deprecated"):

        def _deprecated(_msg: str) -> Any:
            def _decorator(obj: Any) -> Any:
                return obj

            return _decorator

        warnings.deprecated = _deprecated  # type: ignore[attr-defined]

    aiohttp_mod = _ensure_stub_module("aiohttp")
    if not hasattr(aiohttp_mod, "ClientError"):
        aiohttp_mod.ClientError = type("ClientError", (Exception,), {})
    if not hasattr(aiohttp_mod, "ClientTimeout"):
        aiohttp_mod.ClientTimeout = lambda **_kwargs: None

    _ensure_stub_module("homeassistant", is_pkg=True)
    ha_core = _ensure_stub_module("homeassistant.core")
    if not hasattr(ha_core, "HomeAssistant"):
        ha_core.HomeAssistant = type("HomeAssistant", (), {})

    _ensure_stub_module("homeassistant.helpers", is_pkg=True)
    ha_aiohttp = _ensure_stub_module("homeassistant.helpers.aiohttp_client")
    if not hasattr(ha_aiohttp, "async_get_clientsession"):
        ha_aiohttp.async_get_clientsession = lambda _hass: None

    cc_pkg = _ensure_stub_module("custom_components", is_pkg=True)
    cc_pkg.__path__ = [str(REPO_ROOT / "custom_components")]

    comp_pkg = _ensure_stub_module("custom_components.laadpaal_io", is_pkg=True)
    comp_pkg.__path__ = [str(INTEGRATION_DIR)]

    return importlib.import_module("custom_components.laadpaal_io.api")


class TestApiHelpers(unittest.TestCase):
    """Tests for API helper functions and GeoJSON feature parsing."""

    api: Any

    @classmethod
    def setUpClass(cls) -> None:
        """Import the API module once with stubbed HA dependencies."""
        cls.api = _load_api_module()

    def test_build_bbox_ordering_and_clamping(self) -> None:
        """Bounding box returns min_lon,min_lat,max_lon,max_lat and clamps bounds."""
        bbox = self.api.build_bbox(52.370216, 4.895168, 100.0)
        parts = [float(part) for part in bbox.split(",")]
        self.assertEqual(len(parts), 4)
        min_lon, min_lat, max_lon, max_lat = parts
        self.assertLess(min_lon, 4.895168)
        self.assertGreater(max_lon, 4.895168)
        self.assertLess(min_lat, 52.370216)
        self.assertGreater(max_lat, 52.370216)

        clamped = self.api.build_bbox(89.9999, -179.9999, 50000.0)
        c_min_lon, _c_min_lat, _c_max_lon, c_max_lat = (
            float(part) for part in clamped.split(",")
        )
        self.assertEqual(c_min_lon, -180.0)
        self.assertEqual(c_max_lat, 90.0)

    def test_normalize_address(self) -> None:
        """Whitespace, newlines, and casing are normalized."""
        self.assertEqual(
            self.api.normalize_address("  Damrak\r\n  1,  Amsterdam "),
            "damrak 1, amsterdam",
        )

    def test_extract_coordinates_variants(self) -> None:
        """Extract coordinates from flat, nested, and GeoJSON payloads."""
        self.assertEqual(
            self.api.extract_coordinates({"latitude": "52.1", "longitude": 4.3}),
            (52.1, 4.3),
        )
        self.assertEqual(
            self.api.extract_coordinates({"lat": 52.1, "lon": 4.3}),
            (52.1, 4.3),
        )
        self.assertEqual(
            self.api.extract_coordinates({"lat": 52.1, "lng": 4.3}),
            (52.1, 4.3),
        )
        self.assertEqual(
            self.api.extract_coordinates({"coordinates": {"lat": 52.1, "lon": 4.3}}),
            (52.1, 4.3),
        )
        self.assertEqual(
            self.api.extract_coordinates({"geometry": {"coordinates": [4.3, 52.1]}}),
            (52.1, 4.3),
        )
        self.assertIsNone(
            self.api.extract_coordinates({"latitude": float("nan"), "longitude": 4.3})
        )
        self.assertIsNone(
            self.api.extract_coordinates({"latitude": float("inf"), "longitude": 4.3})
        )
        self.assertIsNone(self.api.extract_coordinates({}))

    def test_parse_dotnl_feature_valid_and_aggregation(self) -> None:
        """Valid feature parses and sums connector availabilities."""
        raw = {
            "type": "Feature",
            "id": " feat-1 ",
            "geometry": {"type": "Point", "coordinates": [4.895, 52.37]},
            "properties": {
                "address": "Damrak 1, Amsterdam",
                "cpo_id": " NL-CPO ",
                "operator_name": "TestOperator",
                "owner_name": "TestOwner",
                "availabilities": [
                    {"available": 1, "total": 2},
                    {"available": 0, "total": 2},
                ],
            },
        }
        feature = self.api.parse_dotnl_feature(raw)
        self.assertIsNotNone(feature)
        assert feature is not None
        self.assertEqual(feature.feature_id, "feat-1")
        self.assertEqual(feature.cpo_id, "NL-CPO")
        self.assertEqual(feature.manufacturer, "TestOperator")
        self.assertEqual(feature.available_chargepoints, 1)
        self.assertEqual(feature.total_chargepoints, 4)

    def test_parse_dotnl_feature_rejects_booleans_and_invalid_inputs(self) -> None:
        """Boolean counts and missing/invalid fields are rejected."""
        base = {
            "id": "feat-1",
            "geometry": {"coordinates": [4.895, 52.37]},
            "properties": {
                "address": "Damrak 1",
                "cpo_id": "NL-CPO",
                "availabilities": [{"available": True, "total": 2}],
            },
        }
        self.assertIsNone(self.api.parse_dotnl_feature(base))
        self.assertIsNone(self.api.parse_dotnl_feature("not-a-mapping"))
        self.assertIsNone(self.api.parse_dotnl_feature({"id": "  "}))
