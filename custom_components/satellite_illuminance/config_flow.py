"""Set up Satellite Illuminance from the Home Assistant UI."""

from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_RADIUS,
    CONF_SMOOTHING,
    CONF_STARTUP_GRACE,
    DEFAULT_RADIUS,
    DEFAULT_SMOOTHING,
    DEFAULT_STARTUP_GRACE,
    DOMAIN,
)


def settings_schema(settings: dict[str, Any]) -> vol.Schema:
    """Build the schema for setup and options."""
    return vol.Schema(
        {
            vol.Required(
                CONF_RADIUS, default=settings.get(CONF_RADIUS, DEFAULT_RADIUS)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=2,
                    max=50,
                    step=1,
                    unit_of_measurement="km",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_SMOOTHING, default=settings.get(CONF_SMOOTHING, DEFAULT_SMOOTHING)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=120,
                    step=1,
                    unit_of_measurement="min",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_STARTUP_GRACE,
                default=settings.get(CONF_STARTUP_GRACE, DEFAULT_STARTUP_GRACE),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=120,
                    step=1,
                    unit_of_measurement="min",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
        }
    )


class SatelliteIlluminanceConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure the home location's illuminance sensor."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Create one entry for the Home Assistant location."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(
                title="Satellite Illuminance", data=user_input
            )
        return self.async_show_form(step_id="user", data_schema=settings_schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        """Return the options flow."""
        return SatelliteIlluminanceOptionsFlow()


class SatelliteIlluminanceOptionsFlow(config_entries.OptionsFlowWithReload):
    """Edit cloud sampling settings and reload the entry."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        """Save updated settings."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        settings = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(
            step_id="init", data_schema=settings_schema(settings)
        )
