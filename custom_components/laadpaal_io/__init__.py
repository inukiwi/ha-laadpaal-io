"""The Laadpaal.io integration."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError

from .api import DotNlApi
from .const import CONF_CHARGEPOINT_STATUS, CONF_FEATURE_ID, DOMAIN
from .coordinator import LaadpaalCoordinator
from .migrations import (
    async_create_migration_issue,
    async_migrate_entry as migrate_v1_to_v2,
    has_dotnl_config,
)
from .ocpi import OcpiCoordinator, async_get_ocpi_coordinator

_PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


@dataclass
class LaadpaalData:
    """Data stored in runtime_data."""

    api: DotNlApi
    coordinator: LaadpaalCoordinator
    ocpi_coordinator: OcpiCoordinator | None = None


type LaadpaalConfigEntry = ConfigEntry[LaadpaalData]


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate config entries to the current version."""
    if entry.version >= 2:
        return True

    return await migrate_v1_to_v2(hass, entry)


async def async_setup_entry(hass: HomeAssistant, entry: LaadpaalConfigEntry) -> bool:
    """Set up Laadpaal.io from a config entry."""
    if entry.version < 2 or not has_dotnl_config(entry.data):
        async_create_migration_issue(hass, entry)
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="migration_reconfigure_required",
            translation_placeholders={"entry_title": entry.title},
        )

    api = DotNlApi(hass)
    coordinator = LaadpaalCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()

    ocpi_coordinator: OcpiCoordinator | None = None
    if entry.options.get(CONF_CHARGEPOINT_STATUS, False):
        ocpi_coordinator = async_get_ocpi_coordinator(hass)
        feature_id = entry.data[CONF_FEATURE_ID]
        ocpi_coordinator.async_register(feature_id)
        entry.async_on_unload(lambda: ocpi_coordinator.async_unregister(feature_id))
        if ocpi_coordinator.data is None or feature_id not in ocpi_coordinator.data:
            # Debounced, so entries that load together share one download.
            await ocpi_coordinator.async_request_refresh()

        last_counts: tuple[int, int] | None = None
        if coordinator.data is not None:
            last_counts = (
                coordinator.data.available_chargepoints,
                coordinator.data.total_chargepoints,
            )
            ocpi_coordinator.async_station_expected(feature_id, *last_counts)

        @callback
        def _async_station_updated() -> None:
            """Pass changed availability counts on to the OCPI coordinator."""
            nonlocal last_counts
            if coordinator.data is None or not coordinator.last_update_success:
                return
            counts = (
                coordinator.data.available_chargepoints,
                coordinator.data.total_chargepoints,
            )
            if counts == last_counts:
                return
            last_counts = counts
            entry.async_create_background_task(
                hass,
                ocpi_coordinator.async_station_changed(feature_id, *counts),
                f"laadpaal_io_ocpi_{feature_id}",
            )

        entry.async_on_unload(coordinator.async_add_listener(_async_station_updated))

    entry.runtime_data = LaadpaalData(
        api=api, coordinator=coordinator, ocpi_coordinator=ocpi_coordinator
    )

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)

    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when its options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: LaadpaalConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)
