"""Satellite Illuminance integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_RADIUS, CONF_SMOOTHING, DEFAULT_RADIUS, DEFAULT_SMOOTHING
from .coordinator import IlluminanceCoordinator

type SatelliteIlluminanceEntry = ConfigEntry[IlluminanceCoordinator]

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(
    hass: HomeAssistant, entry: SatelliteIlluminanceEntry
) -> bool:
    """Set up the sensor and start live cloud polling."""
    settings = {**entry.data, **entry.options}
    coordinator = IlluminanceCoordinator(
        hass,
        entry,
        settings.get(CONF_RADIUS, DEFAULT_RADIUS),
        settings.get(CONF_SMOOTHING, DEFAULT_SMOOTHING),
    )
    entry.runtime_data = coordinator
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(coordinator.start_cloud_updates())
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: SatelliteIlluminanceEntry
) -> bool:
    """Unload the sensor platform."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
