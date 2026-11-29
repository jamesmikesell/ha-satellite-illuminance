"""Update local solar estimates separately from NOAA downloads."""

import logging
from asyncio import Task
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import mean
from xml.etree.ElementTree import ParseError

from aiohttp import ClientError
from astral import Observer
from astral.sun import elevation
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import MAX_CLOUD_AGE_MINUTES, MIN_COD_SOLAR_ELEVATION
from .goes import GoesClient, Observation, sectors
from .model import clear_sky_lux, cloud_transmission

_LOGGER = logging.getLogger(__name__)
_MAX_AGE = timedelta(minutes=MAX_CLOUD_AGE_MINUTES)


@dataclass(frozen=True)
class Estimate:
    """Current horizontal illuminance and its inputs."""

    lux: float
    clear_lux: float
    elevation: float
    depth: float | None
    cloud_fraction: float | None
    scan: Observation | None
    status: str
    cloud_data_held_for_dusk: bool = False


class IlluminanceCoordinator(DataUpdateCoordinator[Estimate]):
    """Calculate illuminance every minute and check NOAA independently."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, radius: float, smoothing: float
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="Satellite Illuminance",
            update_interval=timedelta(minutes=1),
        )
        self.radius = radius
        self.smoothing = timedelta(minutes=smoothing)
        self.client = GoesClient(
            async_get_clientsession(hass), hass.async_add_executor_job
        )
        self.history: list[Observation] = []
        self._holding_clouds_at_dusk = False
        self._location: tuple[float, float] | None = None
        self._entry = entry
        self._task: Task[None] | None = None

    @callback
    def start_cloud_updates(self) -> Callable[[], None]:
        """Schedule polling and launch an initial check in the background."""
        unsubscribe = async_track_time_interval(
            self.hass,
            self._schedule_cloud_update,
            timedelta(minutes=5),
            cancel_on_shutdown=True,
        )
        self._schedule_cloud_update(dt_util.utcnow())
        return unsubscribe

    @callback
    def _schedule_cloud_update(self, now: datetime) -> None:
        if self._task is None or self._task.done():
            self._task = self._entry.async_create_background_task(
                self.hass, self._update_cloud(now), "Satellite Illuminance NOAA scan"
            )

    def _position(self, now: datetime) -> tuple[float, float, float, float]:
        config = self.hass.config
        latitude, longitude = config.latitude, config.longitude
        altitude = config.elevation
        angle = elevation(Observer(latitude, longitude), now, with_refraction=False)
        return latitude, longitude, altitude, angle

    def _sync_location(self, latitude: float, longitude: float) -> None:
        location = (latitude, longitude)
        if location != self._location:
            self._location = location
            self.history.clear()
            self._holding_clouds_at_dusk = False
            self.client.checked.clear()

    async def _update_cloud(self, now: datetime) -> None:
        latitude, longitude, _, angle = self._position(now)
        self._sync_location(latitude, longitude)
        if angle < MIN_COD_SOLAR_ELEVATION:
            return
        previous = self.history[-1] if self.history else None
        try:
            scan = await self.client.latest(
                now, latitude, longitude, self.radius, previous
            )
        except (
            ClientError,
            TimeoutError,
            ParseError,
            OSError,
            KeyError,
            ValueError,
        ) as err:
            _LOGGER.debug("Unable to retrieve NOAA cloud data: %s", err)
            return
        if (latitude, longitude) != (
            self.hass.config.latitude,
            self.hass.config.longitude,
        ):
            # Any cache entries created during this request belong to the old location.
            self.client.checked.clear()
            return
        if scan is not None:
            cutoff = scan.observed - self.smoothing
            self.history = [item for item in self.history if item.observed >= cutoff]
            self.history.append(scan)
            await self.async_request_refresh()

    async def _async_update_data(self) -> Estimate:
        now = dt_util.utcnow()
        latitude, longitude, altitude, angle = self._position(now)
        self._sync_location(latitude, longitude)
        clear = clear_sky_lux(angle, altitude, now)
        latest = self.history[-1] if self.history else None
        fresh = latest is not None and now - latest.observed <= _MAX_AGE
        # Carry a fresh correction into dusk so expiring a scan doesn't cause a
        # jump to clear-sky lux. The model fades the correction to zero at -6°.
        self._holding_clouds_at_dusk = (
            -6 < angle < MIN_COD_SOLAR_ELEVATION
            and angle <= self._position(now - timedelta(minutes=1))[3]
            and (fresh or self._holding_clouds_at_dusk)
        )
        if angle <= -6:
            status = "night" if angle <= -18 else "twilight"
        elif not sectors(latitude, longitude):
            status = "outside_coverage"
        elif latest is not None and (fresh or self._holding_clouds_at_dusk):
            depth = mean(item.depth for item in self.history)
            fraction = mean(item.cloud_fraction for item in self.history)
            return Estimate(
                clear * cloud_transmission(angle, depth, fraction),
                clear,
                angle,
                depth,
                fraction,
                latest,
                "satellite",
                self._holding_clouds_at_dusk,
            )
        else:
            status = "stale" if latest else "waiting_for_scan"
        return Estimate(clear, clear, angle, None, None, None, status)
