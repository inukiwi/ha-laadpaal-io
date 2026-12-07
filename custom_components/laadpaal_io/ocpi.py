"""Per charge point (EVSE) status from the NDW DOT-NL OCPI export.

The DOT-NL GeoJSON API only reports aggregated availability per connector type.
The status of the individual charge points is only published in the nationwide
OCPI locations export, a single gzipped JSON array of all locations in The
Netherlands. This module downloads that export once per interval for all
configured charging stations and decodes it location by location, keeping only
the locations that are needed.
"""

from __future__ import annotations

import codecs
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import timedelta
import json
import logging
from typing import Any
import zlib

import aiohttp
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, OCPI_LOCATIONS_URL, OCPI_SCAN_INTERVAL_SECONDS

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
    status enabled.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the shared coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="Laadpaal.io charge point status",
            config_entry=None,
            update_interval=timedelta(seconds=OCPI_SCAN_INTERVAL_SECONDS),
            # Collect the registrations of all entries at startup into one download.
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=10, immediate=False
            ),
        )
        self.api = OcpiApi(hass)
        self._feature_ids: dict[str, int] = {}

    @callback
    def async_register(self, feature_id: str) -> None:
        """Start tracking the charge points of a charging station."""
        self._feature_ids[feature_id] = self._feature_ids.get(feature_id, 0) + 1

    @callback
    def async_unregister(self, feature_id: str) -> None:
        """Stop tracking the charge points of a charging station."""
        count = self._feature_ids.get(feature_id, 0) - 1
        if count > 0:
            self._feature_ids[feature_id] = count
        else:
            self._feature_ids.pop(feature_id, None)

    @property
    def feature_ids(self) -> set[str]:
        """Return the tracked charging stations."""
        return set(self._feature_ids)

    async def _async_update_data(self) -> dict[str, tuple[OcpiEvse, ...]]:
        """Download the export and extract the tracked charging stations."""
        feature_ids = self.feature_ids
        if not feature_ids:
            return {}
        try:
            payload = await self.api.async_download()
        except ConnectionError as err:
            raise UpdateFailed(str(err)) from err
        try:
            return await self.hass.async_add_executor_job(
                extract_evses, payload, feature_ids
            )
        except ValueError as err:
            raise UpdateFailed(f"Invalid NDW OCPI export: {err}") from err


@callback
def async_get_ocpi_coordinator(hass: HomeAssistant) -> OcpiCoordinator:
    """Return the shared OCPI coordinator, creating it on first use."""
    domain_data: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    coordinator = domain_data.get(_DATA_KEY)
    if coordinator is None:
        coordinator = OcpiCoordinator(hass)
        domain_data[_DATA_KEY] = coordinator
    return coordinator
