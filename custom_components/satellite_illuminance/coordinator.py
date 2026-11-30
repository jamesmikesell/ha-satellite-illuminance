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
from .model import clear_sky_lux, cloud_transmission, fade_cloud_transmission

_LOGGER = logging.getLogger(__name__)
_MAX_AGE = timedelta(minutes=MAX_CLOUD_AGE_MINUTES)
_MASK_TRANSITION = timedelta(minutes=5)
_COD_TRANSITION = timedelta(minutes=10)
_MASK_EXPIRY_FADE = timedelta(minutes=10)
# An overcast mask without COD gets a conservative, uncalibrated reduction.
_MASK_ONLY_ATTENUATION = 0.30


def progress(elapsed: timedelta, duration: timedelta) -> float:
    """Return the fraction of a timed transition that has elapsed."""
    return min(1.0, max(0.0, elapsed / duration))


@dataclass
class MaskTransition:
    """Blend successive averaged cloud masks over one polling interval."""

    started: datetime
    initial_cover: float
    initial_weight: float
    target: float

    def at(self, now: datetime) -> tuple[float, float]:
        weight = progress(now - self.started, _MASK_TRANSITION)
        return (
            (1 - weight) * self.initial_cover + weight * self.target,
            (1 - weight) * self.initial_weight + weight,
        )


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
    mask: Observation | None = None
    mask_weight: float = 0.0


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
        self._mask_history: list[Observation] = []
        self._mask_transition: MaskTransition | None = None
        self._cod_handoff: datetime | None = None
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
            self._mask_history.clear()
            self._mask_transition = None
            self._cod_handoff = None
            self._holding_clouds_at_dusk = False
            self.client.checked.clear()

    async def _update_cloud(self, now: datetime) -> None:
        latitude, longitude, _, angle = self._position(now)
        self._sync_location(latitude, longitude)
        if angle <= -6:
            return
        mask_only = angle < MIN_COD_SOLAR_ELEVATION
        history = self._mask_history if mask_only else self.history
        previous = history[-1] if history else None
        try:
            scan = await self.client.latest(
                now, latitude, longitude, self.radius, previous, mask_only=mask_only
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
        if scan is None:
            return
        received = dt_util.utcnow()
        if mask_only:
            cover, weight, _ = self._mask_at(received)
        elif previous is None or received - previous.observed > _MAX_AGE:
            _, weight, _ = self._mask_at(received)
            self._cod_handoff = received if weight else None
        cutoff = scan.observed - self.smoothing
        history[:] = [item for item in history if item.observed >= cutoff]
        history.append(scan)
        if mask_only:
            target = mean(item.cloud_fraction for item in history)
            self._mask_transition = MaskTransition(received, cover, weight, target)
        await self.async_request_refresh()

    def _mask_at(self, now: datetime) -> tuple[float, float, Observation | None]:
        if not self._mask_history or self._mask_transition is None:
            return 0.0, 0.0, None
        latest = self._mask_history[-1]
        freshness = progress(_MAX_AGE - (now - latest.observed), _MASK_EXPIRY_FADE)
        cover, weight = self._mask_transition.at(now)
        return cover * freshness, weight * freshness, latest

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
            return Estimate(clear, clear, angle, None, None, None, status)
        if not sectors(latitude, longitude):
            return Estimate(clear, clear, angle, None, None, None, "outside_coverage")

        cover, mask_weight, mask = self._mask_at(now)
        if latest is not None and (fresh or self._holding_clouds_at_dusk):
            depth = mean(item.depth for item in self.history if item.depth is not None)
            fraction = mean(item.cloud_fraction for item in self.history)
            transmission = cloud_transmission(angle, depth, fraction)
            if self._holding_clouds_at_dusk:
                # Keep the daytime optical depth of the cloudy pixels while
                # the mask updates how much of the area those clouds occupy.
                overcast = (
                    cloud_transmission(angle, depth / fraction, 1)
                    if fraction
                    else 1 - _MASK_ONLY_ATTENUATION
                )
                transmission = (
                    transmission * (1 - mask_weight)
                    + mask_weight
                    - cover * (1 - overcast)
                )
                fraction = fraction * (1 - mask_weight) + cover
            elif self._cod_handoff is not None:
                blend = progress(now - self._cod_handoff, _COD_TRANSITION)
                transmission = blend * transmission + (1 - blend) * (
                    1 - cover * _MASK_ONLY_ATTENUATION
                )
                mask_weight *= 1 - blend
                fraction = fraction * blend + cover * (1 - blend)
            else:
                mask_weight = 0.0
            return Estimate(
                clear * fade_cloud_transmission(angle, transmission),
                clear,
                angle,
                depth,
                fraction,
                latest,
                "satellite",
                self._holding_clouds_at_dusk,
                mask if mask_weight else None,
                mask_weight,
            )
        if mask is not None and mask_weight:
            transmission = 1 - cover * _MASK_ONLY_ATTENUATION
            return Estimate(
                clear * fade_cloud_transmission(angle, transmission),
                clear,
                angle,
                None,
                cover / mask_weight,
                mask,
                "infrared_cloud_mask",
                mask=mask,
                mask_weight=mask_weight,
            )
        status = "stale" if latest else "waiting_for_scan"
        return Estimate(clear, clear, angle, None, None, None, status)
