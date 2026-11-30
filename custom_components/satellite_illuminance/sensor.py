"""Expose the outdoor illuminance estimate as a Home Assistant sensor."""

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import LIGHT_LUX
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import SatelliteIlluminanceEntry
from .coordinator import IlluminanceCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SatelliteIlluminanceEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Register the entity."""
    async_add_entities([OutdoorIlluminanceSensor(entry)])


class OutdoorIlluminanceSensor(CoordinatorEntity[IlluminanceCoordinator], SensorEntity):
    """Estimated global horizontal illuminance."""

    _attr_has_entity_name = True
    _attr_translation_key = "outdoor_illuminance"
    _attr_device_class = SensorDeviceClass.ILLUMINANCE
    _attr_native_unit_of_measurement = LIGHT_LUX
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, entry: SatelliteIlluminanceEntry) -> None:
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.entry_id}_outdoor_illuminance"

    @property
    def native_value(self) -> int | None:
        """Return the estimate rounded to the nearest whole lux."""
        lux = self.coordinator.data.lux
        return round(lux) if lux is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the inputs and satellite data status."""
        data = self.coordinator.data
        attributes = {
            "clear_sky_lux": round(data.clear_lux, 5),
            "solar_elevation": round(data.elevation, 2),
            "cloud_data_status": data.status,
            "fitted_model_weight": round(data.fitted_model_weight, 3),
        }
        if data.scan is not None:
            attributes.update(
                cloud_fraction=round(data.cloud_fraction, 3),
                cloud_data_held_for_dusk=data.cloud_data_held_for_dusk,
                valid_pixel_fraction=round(data.scan.valid_fraction, 3),
                satellite=f"GOES-{data.scan.source.satellite}",
                satellite_sector="CONUS"
                if data.scan.source.name == "C"
                else "Full Disk",
                satellite_scan_time=data.scan.observed.isoformat(),
            )
        if data.depth is not None:
            attributes["cloud_optical_depth"] = round(data.depth, 2)
        if data.mask is not None:
            attributes.update(
                infrared_mask_scan_time=data.mask.observed.isoformat(),
                infrared_mask_weight=round(data.mask_weight, 3),
            )
        return attributes
