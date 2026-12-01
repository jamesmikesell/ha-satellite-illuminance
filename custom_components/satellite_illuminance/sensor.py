"""Expose outdoor illuminance and cloud diagnostics."""

from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import LIGHT_LUX, PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import SatelliteIlluminanceEntry
from .coordinator import IlluminanceCoordinator


@dataclass(frozen=True, kw_only=True)
class CloudCoverDescription(SensorEntityDescription):
    """Identify a cloud fraction in the coordinator estimate."""

    native_unit_of_measurement: str = PERCENTAGE
    state_class: SensorStateClass = SensorStateClass.MEASUREMENT
    entity_category: EntityCategory = EntityCategory.DIAGNOSTIC
    entity_registry_enabled_default: bool = False


_CLOUD_COVER = (
    CloudCoverDescription(
        key="daytime_cloud_fraction", translation_key="daytime_cloud_cover"
    ),
    CloudCoverDescription(
        key="infrared_cloud_fraction", translation_key="infrared_cloud_cover"
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SatelliteIlluminanceEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Register the illuminance and cloud diagnostic entities."""
    async_add_entities(
        [
            OutdoorIlluminanceSensor(entry),
            *(CloudCoverSensor(entry, description) for description in _CLOUD_COVER),
        ]
    )


class CloudCoverSensor(CoordinatorEntity[IlluminanceCoordinator], SensorEntity):
    """Smoothed cloud cover from one NOAA observation stream."""

    _attr_has_entity_name = True

    def __init__(
        self, entry: SatelliteIlluminanceEntry, description: CloudCoverDescription
    ) -> None:
        super().__init__(entry.runtime_data)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.translation_key}"

    @property
    def native_value(self) -> float | None:
        """Return the smoothed cloud fraction as a percentage."""
        fraction = getattr(self.coordinator.data, self.entity_description.key)
        return round(fraction * 100, 1) if fraction is not None else None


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
