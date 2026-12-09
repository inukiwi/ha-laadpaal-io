"""Binary sensors for the Laadpaal.io integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import LaadpaalConfigEntry
from .const import CONF_FEATURE_ID, CONF_LOCATION_ID
from .coordinator import LaadpaalCoordinator
from .ocpi import OcpiCoordinator, OcpiEvse


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LaadpaalConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the charging station binary sensor."""
    coordinator = entry.runtime_data.coordinator
    unique_id_base = entry.data.get(CONF_LOCATION_ID) or entry.data[CONF_FEATURE_ID]

    async_add_entities([ChargingStationAvailableSensor(coordinator, unique_id_base)])

    ocpi_coordinator = entry.runtime_data.ocpi_coordinator
    if ocpi_coordinator is None:
        return

    feature_id: str = entry.data[CONF_FEATURE_ID]
    known_uids: set[str] = set()

    @callback
    def _async_add_new_chargepoints() -> None:
        """Add an entity for every charge point not seen before."""
        evses = (ocpi_coordinator.data or {}).get(feature_id, ())
        new_entities = [
            ChargePointAvailableSensor(
                ocpi_coordinator, coordinator, feature_id, unique_id_base, evse
            )
            for evse in evses
            if evse.uid not in known_uids
        ]
        if new_entities:
            known_uids.update(entity.evse_uid for entity in new_entities)
            async_add_entities(new_entities)

    _async_add_new_chargepoints()
    entry.async_on_unload(
        ocpi_coordinator.async_add_listener(_async_add_new_chargepoints)
    )


class ChargingStationAvailableSensor(
    CoordinatorEntity[LaadpaalCoordinator], BinarySensorEntity
):
    """Sensor to indicate if the charging station has available charge points."""

    _attr_has_entity_name = True
    _attr_translation_key = "chargingstation_available"

    def __init__(self, coordinator: LaadpaalCoordinator, unique_id_base: str) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{unique_id_base}_available"

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information for the charging station."""
        return self.coordinator.device_info

    @property
    def is_on(self) -> bool | None:
        """Check if there are available charge points."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.available_chargepoints > 0

    @property
    def icon(self) -> str:
        """Return the icon based on the charge point status."""
        if self.is_on:
            return "mdi:car-off"
        return "mdi:car-electric"


class ChargePointAvailableSensor(
    CoordinatorEntity[OcpiCoordinator], BinarySensorEntity
):
    """Availability of a single charge point (EVSE) of the charging station."""

    _attr_has_entity_name = True
    _attr_translation_key = "chargepoint_available"

    def __init__(
        self,
        coordinator: OcpiCoordinator,
        station_coordinator: LaadpaalCoordinator,
        feature_id: str,
        unique_id_base: str,
        evse: OcpiEvse,
    ) -> None:
        """Initialize the charge point sensor."""
        super().__init__(coordinator)
        self._station_coordinator = station_coordinator
        self._feature_id = feature_id
        self.evse_uid = evse.uid
        self._attr_unique_id = f"{unique_id_base}_{evse.uid}_chargepoint_available"
        # The physical reference is the code printed on the charge point.
        self._attr_name = evse.physical_reference or evse.evse_id or evse.uid

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information for the charging station."""
        return self._station_coordinator.device_info

    @property
    def _evse(self) -> OcpiEvse | None:
        """Return the current data of this charge point."""
        evses = (self.coordinator.data or {}).get(self._feature_id, ())
        return next((evse for evse in evses if evse.uid == self.evse_uid), None)

    @property
    def available(self) -> bool:
        """Return True if the charge point is present in the latest export."""
        return super().available and self._evse is not None

    @property
    def is_on(self) -> bool | None:
        """Return True if the charge point is available."""
        evse = self._evse
        return evse.is_available if evse is not None else None

    @property
    def icon(self) -> str:
        """Return the icon based on the charge point status."""
        if self.is_on:
            return "mdi:ev-plug-type2"
        return "mdi:car-electric"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the OCPI status details of the charge point."""
        evse = self._evse
        if evse is None:
            return {}
        return {
            "status": evse.status,
            "evse_uid": evse.uid,
            "evse_id": evse.evse_id,
            "physical_reference": evse.physical_reference,
            "last_updated": evse.last_updated,
        }
