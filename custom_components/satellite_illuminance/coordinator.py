"""Update local solar estimates separately from NOAA downloads."""

import logging
from asyncio import Task, gather
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from math import isfinite
from xml.etree.ElementTree import ParseError

from aiohttp import ClientError
from astral import Observer
from astral.sun import elevation
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    DEFAULT_STARTUP_GRACE,
    DOMAIN,
    MAX_CLOUD_AGE_MINUTES,
    MIN_COD_SOLAR_ELEVATION,
)
from .goes import GoesClient, Observation, Sector, sectors
from .model import clear_sky_lux, cloud_transmission, fade_cloud_transmission
from .twilight import blend_weight, predict_lux

_LOGGER = logging.getLogger(__name__)
_MAX_AGE = timedelta(minutes=MAX_CLOUD_AGE_MINUTES)
_COD_TRANSITION = timedelta(minutes=10)
_MASK_EXPIRY_FADE = timedelta(minutes=10)
_CLOUD_POLL_INTERVAL = timedelta(minutes=5)
_TWILIGHT_TRANSITION = timedelta(minutes=15)
# An overcast mask without COD gets a conservative, uncalibrated reduction.
_MASK_ONLY_ATTENUATION = 0.30


def cloud_history_store(hass: HomeAssistant, entry: ConfigEntry) -> Store[dict]:
    """Return the storage for this entry's cloud history."""
    return Store(
        hass, 1, f"{DOMAIN}.{entry.entry_id}.cloud_history", atomic_writes=True
    )


def progress(elapsed: timedelta, duration: timedelta) -> float:
    """Return the fraction of a timed transition that has elapsed."""
    return min(1.0, max(0.0, elapsed / duration))


class CloudHistory:
    """Average each scan over the time it was the latest available sample."""

    def __init__(self, window: timedelta) -> None:
        self._window = window
        self._samples: list[tuple[datetime, Observation]] = []

    @property
    def latest(self) -> Observation | None:
        return self._samples[-1][1] if self._samples else None

    def clear(self) -> None:
        self._samples.clear()

    def append(self, received: datetime, scan: Observation) -> None:
        cutoff = received - self._window
        self._samples.append((received, scan))
        # Keep the sample spanning the start of the window.
        while len(self._samples) > 1 and self._samples[1][0] <= cutoff:
            del self._samples[0]

    def snapshot(self) -> list[dict]:
        """Serialize the samples and their original receipt times."""
        return [
            {
                **asdict(scan),
                "observed": scan.observed.isoformat(),
                "received": received.isoformat(),
            }
            for received, scan in self._samples
        ]

    def restore(self, samples: list[dict], now: datetime, *, mask_only: bool) -> None:
        """Restore a valid history whose latest observation is still fresh."""
        restored = CloudHistory(self._window)
        try:
            for sample in samples:
                received = datetime.fromisoformat(sample["received"])
                observed = datetime.fromisoformat(sample["observed"])
                depth = sample["depth"]
                cover = sample["cloud_fraction"]
                valid = sample["valid_fraction"]
                if (
                    not observed <= received <= now
                    or (restored._samples and received < restored._samples[-1][0])
                    or not 0 <= cover <= 1
                    or not 0 <= valid <= 1
                    or (depth is None) != mask_only
                    or (depth is not None and (not isfinite(depth) or depth < 0))
                ):
                    raise ValueError("Invalid cloud sample")
                restored.append(
                    received,
                    Observation(
                        observed, depth, cover, valid, Sector(**sample["source"])
                    ),
                )
        except (KeyError, TypeError, ValueError):
            _LOGGER.debug("Ignoring invalid saved cloud history")
            return
        if restored.latest is not None and now - restored.latest.observed <= _MAX_AGE:
            self._samples = restored._samples

    def average(self, now: datetime) -> tuple[float | None, float]:
        cutoff = now - self._window
        end = now
        total_seconds = depth_seconds = fraction_sum = depth_sum = 0.0
        for received, scan in reversed(self._samples):
            start = max(received, cutoff)
            seconds = (end - start).total_seconds()
            if seconds > 0:
                total_seconds += seconds
                fraction_sum += seconds * scan.cloud_fraction
                if scan.depth is not None:
                    depth_seconds += seconds
                    depth_sum += seconds * scan.depth
            if start == cutoff:
                break
            end = received
        if total_seconds:
            depth = depth_sum / depth_seconds if depth_seconds else None
            return depth, fraction_sum / total_seconds
        _, scan = self._samples[-1]
        return scan.depth, scan.cloud_fraction


@dataclass(frozen=True)
class Estimate:
    """Current horizontal illuminance and its inputs."""

    lux: float | None
    clear_lux: float
    elevation: float
    depth: float | None
    cloud_fraction: float | None
    scan: Observation | None
    status: str
    cloud_data_held_for_dusk: bool = False
    mask: Observation | None = None
    mask_weight: float = 0.0
    fitted_model_weight: float = 0.0
    daytime_cloud_fraction: float | None = None
    infrared_cloud_fraction: float | None = None


class IlluminanceCoordinator(DataUpdateCoordinator[Estimate]):
    """Calculate illuminance every minute and check NOAA independently."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        radius: float,
        smoothing: float,
        *,
        startup_grace: float = DEFAULT_STARTUP_GRACE,
        twilight_model: dict | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="Satellite Illuminance",
            update_interval=timedelta(minutes=1),
        )
        self.radius = radius
        self.client = GoesClient(
            async_get_clientsession(hass), hass.async_add_executor_job
        )
        window = timedelta(minutes=smoothing)
        self.history = CloudHistory(window)
        self._mask_history = CloudHistory(window)
        self._cod_handoff: datetime | None = None
        self._holding_clouds_at_dusk = False
        self._startup_grace = timedelta(minutes=startup_grace)
        self._startup_deadline: datetime | None = None
        self._twilight_model = twilight_model
        self._twilight_previous: list[tuple[float, dict[str, float]]] = []
        self._twilight_current: dict[str, float] = {}
        self._twilight_received: datetime | None = None
        self._location: tuple[float, float] | None = None
        self._entry = entry
        self._task: Task[None] | None = None
        self._store: Store[dict] | None = None

    async def async_restore_cloud_history(self) -> None:
        """Restore local scan inputs before the first estimate."""
        self._store = cloud_history_store(self.hass, self._entry)
        try:
            saved = await self._store.async_load()
        except (HomeAssistantError, OSError) as err:
            _LOGGER.warning("Unable to load saved cloud history: %s", err)
            return
        latitude, longitude = self.hass.config.latitude, self.hass.config.longitude
        if not isinstance(saved, dict) or saved.get("sampling") != [
            latitude,
            longitude,
            self.radius,
        ]:
            return
        self._sync_location(latitude, longitude)
        now = dt_util.utcnow()
        self.history.restore(saved.get("daytime", []), now, mask_only=False)
        self._mask_history.restore(saved.get("infrared", []), now, mask_only=True)
        handoff = saved.get("cod_handoff")
        if self.history.latest is not None and isinstance(handoff, str):
            try:
                started = datetime.fromisoformat(handoff)
                if timedelta(0) <= now - started < _COD_TRANSITION:
                    self._cod_handoff = started
            except (TypeError, ValueError):
                _LOGGER.debug("Ignoring invalid saved cloud handoff time")

    @callback
    def start_cloud_updates(self) -> Callable[[], None]:
        """Schedule polling and launch an initial check in the background."""
        unsubscribe = async_track_time_interval(
            self.hass,
            self._schedule_cloud_update,
            _CLOUD_POLL_INTERVAL,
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
            self._cod_handoff = None
            self._holding_clouds_at_dusk = False
            self.client.checked.clear()
            self.client.twilight_samples.clear()
            self._twilight_previous = []
            self._twilight_current = {}
            self._twilight_received = None

    async def _update_cloud(self, now: datetime) -> None:
        latitude, longitude, _, angle = self._position(now)
        self._sync_location(latitude, longitude)
        if angle <= -6:
            return
        if self._twilight_model is not None and -1 <= angle <= 16:
            await gather(
                self._update_legacy_cloud(now, latitude, longitude, angle),
                self._update_twilight_cloud(now, latitude, longitude),
            )
        else:
            await self._update_legacy_cloud(now, latitude, longitude, angle)

    async def _update_twilight_cloud(
        self, now: datetime, latitude: float, longitude: float
    ) -> None:
        features = await self.client.twilight_features(
            now, latitude, longitude, self.radius
        )
        if (latitude, longitude) != (
            self.hass.config.latitude,
            self.hass.config.longitude,
        ):
            self.client.twilight_samples.clear()
            return
        received = dt_util.utcnow()
        self._twilight_previous = self._twilight_mix(received)
        # The fit was evaluated with a usable mask. Treat a missing mask as
        # missing fitted input and crossfade back to the existing estimate.
        self._twilight_current = features if "cloud_fraction" in features else {}
        self._twilight_received = received
        await self.async_request_refresh()

    def _twilight_mix(self, now: datetime) -> list[tuple[float, dict[str, float]]]:
        if self._twilight_received is None:
            return []
        elapsed = now - self._twilight_received
        duration = (
            _TWILIGHT_TRANSITION if self._twilight_current else _CLOUD_POLL_INTERVAL
        )
        blend = progress(elapsed, duration)
        freshness = progress(2 * _CLOUD_POLL_INTERVAL - elapsed, _CLOUD_POLL_INTERVAL)
        # Preserve the current mixture if a new result arrives before the
        # previous transition finishes. Discard sub-per-mille contributions.
        mix = [
            (adjusted, features)
            for weight, features in self._twilight_previous
            if (adjusted := weight * (1 - blend) * freshness) >= 0.001
        ]
        if self._twilight_current and blend * freshness:
            mix.append((blend * freshness, self._twilight_current))
        return mix

    async def _update_legacy_cloud(
        self, now: datetime, latitude: float, longitude: float, angle: float
    ) -> None:
        mask_only = angle < MIN_COD_SOLAR_ELEVATION
        history = self._mask_history if mask_only else self.history
        previous = history.latest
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
        if previous is None or received - previous.observed > _MAX_AGE:
            history.clear()
            if not mask_only:
                _, weight, _ = self._mask_at(received)
                self._cod_handoff = received if weight else None
        history.append(received, scan)
        if self._store is not None:
            await self._store.async_save(
                {
                    "sampling": [latitude, longitude, self.radius],
                    "daytime": self.history.snapshot(),
                    "infrared": self._mask_history.snapshot(),
                    "cod_handoff": (
                        self._cod_handoff.isoformat() if self._cod_handoff else None
                    ),
                }
            )
        await self.async_request_refresh()

    def _mask_at(self, now: datetime) -> tuple[float, float, Observation | None]:
        latest = self._mask_history.latest
        if latest is None:
            return 0.0, 0.0, None
        freshness = progress(_MAX_AGE - (now - latest.observed), _MASK_EXPIRY_FADE)
        _, cover = self._mask_history.average(now)
        return cover * freshness, freshness, latest

    async def _async_update_data(self) -> Estimate:
        now = dt_util.utcnow()
        if self._startup_deadline is None:
            self._startup_deadline = now + self._startup_grace
        latitude, longitude, altitude, angle = self._position(now)
        self._sync_location(latitude, longitude)
        clear = clear_sky_lux(angle, altitude, now)
        baseline = self._legacy_estimate(now, latitude, longitude, angle, clear)
        if angle > -6 and baseline.status != "outside_coverage":
            daytime = self.history.latest
            infrared = self._mask_history.latest
            baseline = replace(
                baseline,
                daytime_cloud_fraction=self.history.average(now)[1]
                if daytime is not None and now - daytime.observed <= _MAX_AGE
                else None,
                infrared_cloud_fraction=self._mask_history.average(now)[1]
                if infrared is not None and now - infrared.observed < _MAX_AGE
                else None,
            )
        if now < self._startup_deadline:
            if baseline.scan is not None:
                self._startup_deadline = now
            elif baseline.status in {"waiting_for_scan", "stale"}:
                return replace(baseline, lux=None, status="startup_wait")
        weight = blend_weight(angle)
        model = self._twilight_model
        if not weight or model is None:
            return baseline
        mix = self._twilight_mix(now)
        fitted_weight = weight * sum(fraction for fraction, _ in mix)
        if not fitted_weight:
            return baseline
        assert baseline.lux is not None
        dusk = angle <= self._position(now - timedelta(minutes=1))[3]
        ghi = clear / model["efficacy_lm_per_w"]
        fitted_lux = sum(
            fraction * predict_lux(model, ghi, angle, dusk, features)
            for fraction, features in mix
        )
        return replace(
            baseline,
            lux=baseline.lux * (1 - fitted_weight) + weight * fitted_lux,
            fitted_model_weight=fitted_weight,
        )

    def _legacy_estimate(
        self,
        now: datetime,
        latitude: float,
        longitude: float,
        angle: float,
        clear: float,
    ) -> Estimate:
        latest = self.history.latest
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
            depth, fraction = self.history.average(now)
            assert depth is not None  # The daytime history contains COD scans.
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
