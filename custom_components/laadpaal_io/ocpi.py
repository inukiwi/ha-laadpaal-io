"""Per charge point (EVSE) status from the NDW DOT-NL OCPI export.

The DOT-NL GeoJSON API only reports aggregated availability per connector type.
The status of the individual charge points is only published in the nationwide
OCPI locations export, a single gzipped JSON array of all locations in The
Netherlands. This module downloads that export once per interval for all
configured charging stations and decodes it location by location, keeping only
the locations that are needed.

Because the export is large, it is not polled on a short interval. The small
DOT-NL GeoJSON feature that every station already polls is used as a change
signal: the export is only downloaded when the aggregated availability of a
tracked station changes in a way that cannot be resolved from the counts alone.
"""

from __future__ import annotations

import codecs
from collections.abc import Collection, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
import json
import logging
from typing import Any
import zlib

import aiohttp
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    EVENT_OCPI_UPDATE,
    OCPI_FALLBACK_INTERVAL_SECONDS,
    OCPI_LOCATIONS_URL,
    OCPI_MAX_MISMATCH_RETRIES,
    OCPI_MISMATCH_RETRY_SECONDS,
)

_LOGGER = logging.getLogger(__name__)

_CHUNK_SIZE = 1024 * 1024
# A single location is far smaller than this; keeping at least this much text
# ahead of the decode position means a decode error is a real error and not a
# truncated object.
_MIN_LOOKAHEAD = 4 * 1024 * 1024
_DATA_KEY = "ocpi_coordinator"


@dataclass(frozen=True, slots=True)
class OcpiEvse:
    """Status of a single charge point (EVSE)."""

    uid: str
    evse_id: str | None
    status: str
    physical_reference: str | None
    last_updated: str | None

    @property
    def is_available(self) -> bool:
        """Return True if the charge point can be used right now."""
        return self.status == "AVAILABLE"


def location_key(location: dict[str, Any]) -> str | None:
    """Return the DOT-NL feature ID (country-party-id) of an OCPI location."""
    country = location.get("country_code")
    party = location.get("party_id")
    location_id = location.get("id")
    if not all(
        isinstance(part, str) and part for part in (country, party, location_id)
    ):
        return None
    return f"{country}-{party}-{location_id}"


def _optional_str(value: Any) -> str | None:
    """Return value if it is a non-empty string, otherwise None."""
    return value if isinstance(value, str) and value else None


def parse_evses(location: dict[str, Any]) -> tuple[OcpiEvse, ...]:
    """Convert the EVSE list of an OCPI location to OcpiEvse objects."""
    raw_evses = location.get("evses")
    if not isinstance(raw_evses, list):
        return ()
    evses: list[OcpiEvse] = []
    for raw in raw_evses:
        if not isinstance(raw, dict):
            continue
        uid = _optional_str(raw.get("uid"))
        status = _optional_str(raw.get("status"))
        if uid is None or status is None or status == "REMOVED":
            continue
        evses.append(
            OcpiEvse(
                uid=uid,
                evse_id=_optional_str(raw.get("evse_id")),
                status=status,
                physical_reference=_optional_str(raw.get("physical_reference")),
                last_updated=_optional_str(raw.get("last_updated")),
            )
        )
    return tuple(evses)


def _iter_text(chunks: Iterator[bytes], *, gzipped: bool = True) -> Iterator[str]:
    """Decompress gzip data chunk by chunk and yield decoded text."""
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS) if gzipped else None
    decoder = codecs.getincrementaldecoder("utf-8")()
    for chunk in chunks:
        data = decompressor.decompress(chunk) if decompressor else chunk
        if text := decoder.decode(data):
            yield text
    tail = decompressor.flush() if decompressor else b""
    if text := decoder.decode(tail, final=True):
        yield text


def _iter_gz_chunks(payload: bytes) -> Iterator[bytes]:
    """Yield fixed size chunks of a bytes payload."""
    for start in range(0, len(payload), _CHUNK_SIZE):
        yield payload[start : start + _CHUNK_SIZE]


def iter_locations(text_chunks: Iterator[str]) -> Iterator[dict[str, Any]]:
    """Yield the objects of a top-level JSON array one at a time.

    Only a few megabytes of text are held in memory at once, instead of the
    full export (roughly 190 MB of JSON).
    """
    decoder = json.JSONDecoder()
    chunks = iter(text_chunks)
    buffer = ""
    pos = 0
    exhausted = False
    started = False

    def fill() -> bool:
        """Append the next chunk to the buffer; return False at the end."""
        nonlocal buffer, pos, exhausted
        if exhausted:
            return False
        try:
            buffer = buffer[pos:] + next(chunks)
        except StopIteration:
            exhausted = True
            return False
        pos = 0
        return True

    while True:
        while len(buffer) - pos < _MIN_LOOKAHEAD and fill():
            pass
        # Skip whitespace and separators between the array items.
        while pos < len(buffer) and buffer[pos] in " \t\r\n,":
            pos += 1
        if pos >= len(buffer):
            if exhausted:
                if not started:
                    raise ValueError("OCPI export is empty")
                raise ValueError("OCPI export ends before the closing bracket")
            continue
        char = buffer[pos]
        if not started:
            if char != "[":
                raise ValueError("OCPI export is not a JSON array")
            started = True
            pos += 1
            continue
        if char == "]":
            return
        try:
            obj, end = decoder.raw_decode(buffer, pos)
        except json.JSONDecodeError as err:
            # An object larger than the lookahead: read more and retry.
            if fill():
                continue
            raise ValueError(f"Invalid JSON in OCPI export: {err}") from err
        pos = end
        if isinstance(obj, dict):
            yield obj


def extract_evses(
    payload: bytes, feature_ids: Collection[str]
) -> dict[str, tuple[OcpiEvse, ...]]:
    """Return the charge points of the requested locations from a gzipped export.

    Runs in an executor: decoding the full export is CPU bound.
    """
    wanted = set(feature_ids)
    result: dict[str, tuple[OcpiEvse, ...]] = {}
    if not wanted:
        return result
    # The export is served as a .gz file; accept an already decompressed body too,
    # in case the server ever sends it with a gzip Content-Encoding instead.
    gzipped = payload[:2] == b"\x1f\x8b"
    text = _iter_text(_iter_gz_chunks(payload), gzipped=gzipped)
    for location in iter_locations(text):
        key = location_key(location)
        if key in wanted:
            result[key] = parse_evses(location)
            if len(result) == len(wanted):
                break
    return result


def count_available(evses: Collection[OcpiEvse]) -> int:
    """Return the number of available charge points."""
    return sum(1 for evse in evses if evse.is_available)


def infer_evses(
    evses: tuple[OcpiEvse, ...], available: int, total: int, now: str
) -> tuple[OcpiEvse, ...] | None:
    """Resolve new DOT-NL counts from the known charge points, without a download.

    Returns the (possibly updated) charge points when the counts determine the
    status of every charge point, or None when the export is needed:
    - the counts match the known charge points already: nothing changed for us;
    - every charge point is available: all of them are AVAILABLE now.
    A drop in availability is never inferred, because the new status (charging,
    blocked, out of order) is only in the export.
    """
    if total != len(evses):
        return None
    if available == count_available(evses):
        return evses
    if available == total:
        return tuple(
            evse
            if evse.is_available
            else replace(evse, status="AVAILABLE", last_updated=now)
            for evse in evses
        )
    return None


def _utc_now_iso() -> str:
    """Return the current time in the OCPI timestamp format."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class OcpiApi:
    """Downloader for the NDW OCPI locations export."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the downloader."""
        self._session = async_get_clientsession(hass)

    async def async_download(self) -> bytes:
        """Download the gzipped export (about 16 MB)."""
        try:
            async with self._session.get(
                OCPI_LOCATIONS_URL,
                timeout=aiohttp.ClientTimeout(total=120),
            ) as resp:
                if resp.status == 429:
                    raise ConnectionError("NDW open data rate limit reached (HTTP 429)")
                resp.raise_for_status()
                return await resp.read()
        except TimeoutError as err:
            raise ConnectionError("Timeout downloading the NDW OCPI export") from err
        except aiohttp.ClientError as err:
            raise ConnectionError(
                f"Error downloading the NDW OCPI export: {err}"
            ) from err


class OcpiCoordinator(DataUpdateCoordinator[dict[str, tuple[OcpiEvse, ...]]]):
    """Shared coordinator for the charge point status of all stations.

    One download serves every configured charging station that has charge point
    status enabled. Downloads are triggered by availability changes reported by
    the station coordinators (see async_station_changed), with a long fallback
    interval.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the shared coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="Laadpaal.io charge point status",
            config_entry=None,
            update_interval=timedelta(seconds=OCPI_FALLBACK_INTERVAL_SECONDS),
            # Changes of several stations within the cooldown share one download.
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=10, immediate=False
            ),
        )
        self.api = OcpiApi(hass)
        self._feature_ids: dict[str, int] = {}
        # Latest DOT-NL (available, total) per station, to verify the export.
        self._expected: dict[str, tuple[int, int]] = {}
        self._pending_reasons: set[str] = set()
        self._mismatch_retries = 0
        self._cancel_retry: Any = None

    @callback
    def async_register(self, feature_id: str) -> None:
        """Start tracking the charge points of a charging station."""
        self._feature_ids[feature_id] = self._feature_ids.get(feature_id, 0) + 1
        self._pending_reasons.add("startup")

    @callback
    def async_unregister(self, feature_id: str) -> None:
        """Stop tracking the charge points of a charging station."""
        count = self._feature_ids.get(feature_id, 0) - 1
        if count > 0:
            self._feature_ids[feature_id] = count
        else:
            self._feature_ids.pop(feature_id, None)
            self._expected.pop(feature_id, None)

    @property
    def feature_ids(self) -> set[str]:
        """Return the tracked charging stations."""
        return set(self._feature_ids)

    @callback
    def _fire_event(self, action: str, **data: Any) -> None:
        """Fire an event per decision, so the download rate can be monitored."""
        self.hass.bus.async_fire(EVENT_OCPI_UPDATE, {"action": action, **data})

    @callback
    def async_station_expected(
        self, feature_id: str, available: int, total: int
    ) -> None:
        """Record the current DOT-NL counts of a station without acting on them."""
        self._expected[feature_id] = (available, total)

    async def async_station_changed(
        self, feature_id: str, available: int, total: int
    ) -> None:
        """Handle new DOT-NL counts of a tracked station."""
        self._expected[feature_id] = (available, total)
        evses = (self.data or {}).get(feature_id)
        if evses is not None:
            inferred = infer_evses(evses, available, total, _utc_now_iso())
            if inferred is not None:
                if inferred != evses:
                    # Set directly: async_set_updated_data would also reset the
                    # fallback timer, which should keep correcting any drift.
                    self.data = {**(self.data or {}), feature_id: inferred}
                    self.async_update_listeners()
                self._fire_event(
                    "inferred" if inferred != evses else "unchanged",
                    feature_id=feature_id,
                    available=available,
                    total=total,
                )
                _LOGGER.debug(
                    "Charge point status of %s resolved without download (%s/%s)",
                    feature_id,
                    available,
                    total,
                )
                return
        self._pending_reasons.add(f"change:{feature_id}")
        await self.async_request_refresh()

    @callback
    def _async_retry_mismatch(self, _now: Any) -> None:
        """Download again after the export did not match the DOT-NL counts."""
        self._cancel_retry = None
        self._pending_reasons.add("mismatch_retry")
        self.hass.async_create_task(self.async_request_refresh())

    def _mismatched(self, data: dict[str, tuple[OcpiEvse, ...]]) -> list[str]:
        """Return the stations whose export data disagrees with DOT-NL."""
        mismatched = []
        for feature_id, (available, total) in self._expected.items():
            evses = data.get(feature_id)
            if evses is None:
                continue
            if total == len(evses) and available != count_available(evses):
                mismatched.append(feature_id)
        return mismatched

    async def _async_update_data(self) -> dict[str, tuple[OcpiEvse, ...]]:
        """Download the export and extract the tracked charging stations."""
        feature_ids = self.feature_ids
        if not feature_ids:
            return {}
        reasons = sorted(self._pending_reasons) or ["fallback"]
        self._pending_reasons.clear()
        _LOGGER.info("Downloading the NDW OCPI export (%s)", ", ".join(reasons))
        self._fire_event("download", reasons=reasons)
        try:
            payload = await self.api.async_download()
        except ConnectionError as err:
            raise UpdateFailed(str(err)) from err
        try:
            data = await self.hass.async_add_executor_job(
                extract_evses, payload, feature_ids
            )
        except ValueError as err:
            raise UpdateFailed(f"Invalid NDW OCPI export: {err}") from err

        # The export and the GeoJSON API are refreshed separately; when the
        # export is behind, try again shortly instead of waiting for the fallback.
        mismatched = self._mismatched(data)
        if mismatched and self._mismatch_retries < OCPI_MAX_MISMATCH_RETRIES:
            self._mismatch_retries += 1
            if self._cancel_retry is None:
                self._cancel_retry = async_call_later(
                    self.hass, OCPI_MISMATCH_RETRY_SECONDS, self._async_retry_mismatch
                )
            _LOGGER.debug("OCPI export behind DOT-NL for %s, retrying", mismatched)
        elif not mismatched:
            self._mismatch_retries = 0
        else:
            # Give up until the next change or the fallback.
            self._mismatch_retries = 0
        return data


@callback
def async_get_ocpi_coordinator(hass: HomeAssistant) -> OcpiCoordinator:
    """Return the shared OCPI coordinator, creating it on first use."""
    domain_data: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    coordinator = domain_data.get(_DATA_KEY)
    if coordinator is None:
        coordinator = OcpiCoordinator(hass)
        domain_data[_DATA_KEY] = coordinator
    return coordinator
