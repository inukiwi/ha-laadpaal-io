"""Unit tests for decoding the NDW OCPI export."""

from __future__ import annotations

import gzip
import importlib
import json
from pathlib import Path
import sys
import types
from typing import Any
import unittest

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


def _load_ocpi_module() -> types.ModuleType:
    """Load custom_components.laadpaal_io.ocpi without requiring Home Assistant."""
    aiohttp_mod = _ensure_stub_module("aiohttp")
    if not hasattr(aiohttp_mod, "ClientError"):
        aiohttp_mod.ClientError = type("ClientError", (Exception,), {})
    if not hasattr(aiohttp_mod, "ClientTimeout"):
        aiohttp_mod.ClientTimeout = lambda **_kwargs: None

    _ensure_stub_module("homeassistant", is_pkg=True)
    ha_core = _ensure_stub_module("homeassistant.core")
    if not hasattr(ha_core, "HomeAssistant"):
        ha_core.HomeAssistant = type("HomeAssistant", (), {})
    if not hasattr(ha_core, "callback"):
        ha_core.callback = lambda func: func

    _ensure_stub_module("homeassistant.helpers", is_pkg=True)
    ha_aiohttp = _ensure_stub_module("homeassistant.helpers.aiohttp_client")
    if not hasattr(ha_aiohttp, "async_get_clientsession"):
        ha_aiohttp.async_get_clientsession = lambda _hass: None
    ha_debounce = _ensure_stub_module("homeassistant.helpers.debounce")
    if not hasattr(ha_debounce, "Debouncer"):
        ha_debounce.Debouncer = type("Debouncer", (), {})
    ha_event = _ensure_stub_module("homeassistant.helpers.event")
    if not hasattr(ha_event, "async_call_later"):
        ha_event.async_call_later = lambda *_args, **_kwargs: None
    ha_coordinator = _ensure_stub_module("homeassistant.helpers.update_coordinator")
    if not hasattr(ha_coordinator, "DataUpdateCoordinator"):

        class _DataUpdateCoordinator:
            def __class_getitem__(cls, _item: Any) -> type:
                return cls

        ha_coordinator.DataUpdateCoordinator = _DataUpdateCoordinator
    if not hasattr(ha_coordinator, "UpdateFailed"):
        ha_coordinator.UpdateFailed = type("UpdateFailed", (Exception,), {})

    cc_pkg = _ensure_stub_module("custom_components", is_pkg=True)
    cc_pkg.__path__ = [str(REPO_ROOT / "custom_components")]

    comp_pkg = _ensure_stub_module("custom_components.laadpaal_io", is_pkg=True)
    comp_pkg.__path__ = [str(INTEGRATION_DIR)]

    return importlib.import_module("custom_components.laadpaal_io.ocpi")


def _location(location_id: str, party: str = "NUO", **evse_statuses: str) -> dict:
    """Build a minimal OCPI location with one EVSE per keyword argument."""
    return {
        "country_code": "NL",
        "party_id": party,
        "id": location_id,
        "address": "Teststraat 1",
        "evses": [
            {
                "uid": uid,
                "evse_id": f"NL*{party}*{uid}",
                "status": status,
                "physical_reference": f"REF-{uid}",
                "last_updated": "2026-12-07T21:19:25Z",
                "connectors": [{"id": "1", "standard": "IEC_62196_T2"}],
            }
            for uid, status in evse_statuses.items()
        ],
    }


def _export(locations: list[dict]) -> bytes:
    """Return a gzipped OCPI export like the NDW open data file."""
    return gzip.compress(json.dumps(locations, ensure_ascii=False).encode())


class TestOcpiExport(unittest.TestCase):
    """Tests for extracting charge point status from the OCPI export."""

    ocpi: Any

    @classmethod
    def setUpClass(cls) -> None:
        """Import the module once with stubbed HA dependencies."""
        cls.ocpi = _load_ocpi_module()

    def test_location_key_matches_dotnl_feature_id(self) -> None:
        """The OCPI country, party and id form the DOT-NL feature ID."""
        self.assertEqual(
            self.ocpi.location_key(
                {"country_code": "NL", "party_id": "ALL", "id": "NLLOC003203"}
            ),
            "NL-ALL-NLLOC003203",
        )
        self.assertIsNone(self.ocpi.location_key({"party_id": "ALL", "id": "x"}))

    def test_extract_requested_locations(self) -> None:
        """Only the requested locations are returned, with their charge points."""
        payload = _export(
            [
                _location("aaa", a1="AVAILABLE"),
                _location("bbb", b1="CHARGING", b2="AVAILABLE"),
                _location("ccc", c1="OUTOFORDER"),
            ]
        )
        result = self.ocpi.extract_evses(payload, {"NL-NUO-bbb", "NL-NUO-ccc"})
        self.assertEqual(set(result), {"NL-NUO-bbb", "NL-NUO-ccc"})
        statuses = {evse.uid: evse.status for evse in result["NL-NUO-bbb"]}
        self.assertEqual(statuses, {"b1": "CHARGING", "b2": "AVAILABLE"})
        b2 = next(evse for evse in result["NL-NUO-bbb"] if evse.uid == "b2")
        self.assertTrue(b2.is_available)
        self.assertEqual(b2.physical_reference, "REF-b2")
        self.assertEqual(b2.evse_id, "NL*NUO*b2")
        self.assertFalse(result["NL-NUO-ccc"][0].is_available)

    def test_removed_and_invalid_evses_are_skipped(self) -> None:
        """EVSEs that are removed or lack a uid or status are ignored."""
        location = _location("ddd", d1="REMOVED", d2="AVAILABLE")
        location["evses"].append({"status": "AVAILABLE"})
        location["evses"].append({"uid": "d4"})
        result = self.ocpi.extract_evses(_export([location]), {"NL-NUO-ddd"})
        self.assertEqual([evse.uid for evse in result["NL-NUO-ddd"]], ["d2"])

    def test_small_chunks_and_lookahead(self) -> None:
        """Decoding works when objects span many chunks of the stream."""
        locations = [
            _location(f"loc{i}", **{f"e{i}a": "AVAILABLE", f"e{i}b": "CHARGING"})
            for i in range(200)
        ]
        payload = _export(locations)
        original = (self.ocpi._CHUNK_SIZE, self.ocpi._MIN_LOOKAHEAD)
        self.ocpi._CHUNK_SIZE, self.ocpi._MIN_LOOKAHEAD = 37, 50
        try:
            result = self.ocpi.extract_evses(
                payload, {"NL-NUO-loc0", "NL-NUO-loc123", "NL-NUO-loc199"}
            )
            text = "".join(self.ocpi._iter_text(self.ocpi._iter_gz_chunks(payload)))
            all_locations = list(self.ocpi.iter_locations(iter([text[:5], text[5:]])))
        finally:
            self.ocpi._CHUNK_SIZE, self.ocpi._MIN_LOOKAHEAD = original
        self.assertEqual(len(result), 3)
        self.assertEqual(result["NL-NUO-loc123"][1].status, "CHARGING")
        self.assertEqual(len(all_locations), 200)

    def test_non_ascii_split_over_chunks(self) -> None:
        """Multi-byte characters split over chunk boundaries decode correctly."""
        location = _location("eee", e1="AVAILABLE")
        location["address"] = "Coördinatenweg 1 – Ëindhoven"
        payload = _export([location])
        original = self.ocpi._CHUNK_SIZE
        self.ocpi._CHUNK_SIZE = 3
        try:
            text = "".join(self.ocpi._iter_text(self.ocpi._iter_gz_chunks(payload)))
        finally:
            self.ocpi._CHUNK_SIZE = original
        self.assertEqual(json.loads(text)[0]["address"], location["address"])

    def test_missing_location_and_empty_request(self) -> None:
        """Unknown locations are absent and an empty request decodes nothing."""
        payload = _export([_location("aaa", a1="AVAILABLE")])
        self.assertEqual(self.ocpi.extract_evses(payload, {"NL-NUO-zzz"}), {})
        self.assertEqual(self.ocpi.extract_evses(payload, set()), {})

    def test_uncompressed_payload(self) -> None:
        """An already decompressed export is decoded as well."""
        payload = json.dumps([_location("fff", f1="CHARGING")]).encode()
        result = self.ocpi.extract_evses(payload, {"NL-NUO-fff"})
        self.assertEqual(result["NL-NUO-fff"][0].status, "CHARGING")

    def test_invalid_export(self) -> None:
        """A truncated or non-array export raises ValueError."""
        truncated = gzip.compress(b'[{"country_code": "NL", "party_id": "NUO"')
        with self.assertRaises(ValueError):
            self.ocpi.extract_evses(truncated, {"NL-NUO-aaa"})
        not_array = gzip.compress(b'{"data": []}')
        with self.assertRaises(ValueError):
            self.ocpi.extract_evses(not_array, {"NL-NUO-aaa"})


if __name__ == "__main__":
    unittest.main()


class TestInferEvses(unittest.TestCase):
    """Tests for resolving DOT-NL count changes without a download."""

    ocpi: Any

    @classmethod
    def setUpClass(cls) -> None:
        """Import the module once with stubbed HA dependencies."""
        cls.ocpi = _load_ocpi_module()

    def _evses(self, **statuses: str) -> tuple:
        return self.ocpi.parse_evses(_location("LOC1", **statuses))

    def test_counts_already_match(self) -> None:
        """Counts that match the known charge points need no download."""
        evses = self._evses(a="AVAILABLE", b="CHARGING")
        self.assertIs(self.ocpi.infer_evses(evses, 1, 2, "now"), evses)

    def test_all_available(self) -> None:
        """When every charge point is free, all become AVAILABLE."""
        evses = self._evses(a="AVAILABLE", b="CHARGING")
        result = self.ocpi.infer_evses(evses, 2, 2, "2026-12-08T21:00:00Z")
        self.assertEqual([e.status for e in result], ["AVAILABLE", "AVAILABLE"])
        # Only the charge point that changed gets a new timestamp.
        self.assertEqual(result[0].last_updated, evses[0].last_updated)
        self.assertEqual(result[1].last_updated, "2026-12-08T21:00:00Z")

    def test_drop_needs_download(self) -> None:
        """A drop in availability cannot be inferred: the new status is unknown."""
        evses = self._evses(a="AVAILABLE", b="AVAILABLE")
        self.assertIsNone(self.ocpi.infer_evses(evses, 1, 2, "now"))
        self.assertIsNone(self.ocpi.infer_evses(evses, 0, 2, "now"))

    def test_partial_rise_needs_download(self) -> None:
        """Which charge point became free is unknown when not all are free."""
        evses = self._evses(a="CHARGING", b="CHARGING", c="CHARGING")
        self.assertIsNone(self.ocpi.infer_evses(evses, 1, 3, "now"))

    def test_total_mismatch_needs_download(self) -> None:
        """A different number of charge points means the export is needed."""
        evses = self._evses(a="AVAILABLE")
        self.assertIsNone(self.ocpi.infer_evses(evses, 2, 2, "now"))
