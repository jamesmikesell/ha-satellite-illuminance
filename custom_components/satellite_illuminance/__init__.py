"""Satellite Illuminance integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import (
    CONF_RADIUS,
    CONF_SMOOTHING,
    CONF_STARTUP_GRACE,
    DEFAULT_RADIUS,
    DEFAULT_SMOOTHING,
    DEFAULT_STARTUP_GRACE,
)
from .coordinator import IlluminanceCoordinator, cloud_history_store
from .twilight import load_model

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
        startup_grace=settings.get(CONF_STARTUP_GRACE, DEFAULT_STARTUP_GRACE),
        twilight_model=await hass.async_add_executor_job(load_model),
    )
    entry.runtime_data = coordinator
    await coordinator.async_restore_cloud_history()
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(coordinator.start_cloud_updates())
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: SatelliteIlluminanceEntry
) -> bool:
    """Unload the sensor platform."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, entry: SatelliteIlluminanceEntry
) -> None:
    """Remove the saved cloud history when the config entry is deleted."""
    await cloud_history_store(hass, entry).async_remove()
