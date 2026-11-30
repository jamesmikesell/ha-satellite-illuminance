"""Replay archived NOAA scans through the Satellite Illuminance coordinator."""

import argparse
import asyncio
import csv
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from aiohttp import ClientSession
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from custom_components.satellite_illuminance import coordinator as integration
from custom_components.satellite_illuminance.const import (
    DEFAULT_RADIUS,
    DEFAULT_SMOOTHING,
    DOMAIN,
)
from custom_components.satellite_illuminance.goes import GoesClient, SceneFile, Sector
from custom_components.satellite_illuminance.twilight import load_model

MINUTE = timedelta(minutes=1)


class ArchiveClient(GoesClient):
    """Reuse archive listings and expose files only after NOAA created them."""

    def __init__(self, session: ClientSession) -> None:
        super().__init__(session, self._read_once)
        self.listings: dict[tuple[Sector, str], list[tuple[datetime, SceneFile]]] = {}
        self.samples: dict[tuple[Any, ...], Any] = {}

    async def _read_once(self, read: Callable[..., Any], *args: Any) -> Any:
        if args not in self.samples:
            self.samples[args] = await asyncio.to_thread(read, *args)
        return self.samples[args]

    async def _files(self, source: Sector, prefix: str) -> list[SceneFile]:
        key = (source, prefix)
        if key not in self.listings:
            self.listings[key] = [
                (
                    datetime.strptime(
                        file.key.rsplit("_c", 1)[1][:13], "%Y%j%H%M%S"
                    ).replace(tzinfo=UTC),
                    file,
                )
                for file in await super()._files(source, prefix)
                if "_c" in file.key
            ]
        now = integration.dt_util.utcnow()
        return [file for created, file in self.listings[key] if created <= now]


class ReplayCoordinator(integration.IlluminanceCoordinator):
    """Refresh on simulated minute ticks instead of HA's real-time scheduler."""

    async def async_request_refresh(self) -> None:
        pass


async def replay(
    hass: HomeAssistant,
    args: argparse.Namespace,
    client: ArchiveClient,
    start: datetime,
    end: datetime,
    blend: timedelta,
) -> list[dict[str, Any]]:
    entry = ConfigEntry(
        domain=DOMAIN,
        title="Replay",
        data={},
        options={},
        source="user",
        version=1,
        minor_version=1,
        unique_id=DOMAIN,
        discovery_keys=MappingProxyType({}),
        subentries_data=None,
        pref_disable_new_entities=False,
        pref_disable_polling=False,
    )
    tracker = ReplayCoordinator(
        hass,
        entry,
        args.radius,
        args.smoothing,
        twilight_model=load_model() if args.fitted else None,
    )
    tracker.client = client
    client.checked.clear()
    rows = []
    # Pre-roll to accumulate the configured smoothing history and catch dusk.
    now = start - timedelta(minutes=max(120, args.smoothing + 30))
    with patch.object(integration, "_COD_TRANSITION", blend):
        while now <= end:
            with patch.object(integration.dt_util, "utcnow", return_value=now):
                if int(now.timestamp() // 60) % 5 == args.poll_offset:
                    await tracker._update_cloud(now)
                value = await tracker._async_update_data()
                if now >= start:
                    handoff = tracker._cod_handoff
                    rows.append(
                        {
                            "time": now.astimezone(args.zone),
                            "estimated_lux": (
                                round(value.lux) if value.lux is not None else None
                            ),
                            "clear_sky_lux": round(value.clear_lux, 3),
                            "solar_elevation_deg": round(value.elevation, 3),
                            "status": value.status,
                            "cloud_optical_depth": value.depth,
                            "cloud_fraction": value.cloud_fraction,
                            "mask_weight": round(value.mask_weight, 4),
                            "fitted_model_weight": round(value.fitted_model_weight, 4),
                            "daytime_cod_weight": (
                                integration.progress(now - handoff, blend)
                                if handoff
                                and value.status == "satellite"
                                and not value.cloud_data_held_for_dusk
                                else int(
                                    value.status == "satellite"
                                    and not value.cloud_data_held_for_dusk
                                )
                            ),
                            "satellite": value.scan.source.satellite
                            if value.scan
                            else None,
                            "sector": value.scan.source.name if value.scan else None,
                            "cod_held_for_dusk": value.cloud_data_held_for_dusk,
                            "scan_utc": value.scan.observed if value.scan else None,
                            "mask_scan_utc": value.mask.observed
                            if value.mask
                            else None,
                        }
                    )
            now += MINUTE
    return rows


def chart(output: Path, rows: list[dict[str, Any]], args: argparse.Namespace) -> None:
    plt.switch_backend("Agg")
    times = [row["time"] for row in rows]
    marker = (
        datetime.combine(times[0].date(), args.mark, args.zone) if args.mark else None
    )
    if marker is not None and not times[0] <= marker <= times[-1]:
        marker = None
    ratios = (2.5, 2, 1) if marker else (3, 1)
    fig, axes = plt.subplots(
        len(ratios),
        1,
        figsize=(10, 8 if marker else 6),
        height_ratios=ratios,
        layout="constrained",
    )
    light, providers = axes[0], axes[-1]
    light.plot(
        times,
        [row["clear_sky_lux"] for row in rows],
        "--",
        color="#a16a21",
        label="Clear-sky model",
    )
    light.plot(
        times,
        [row["estimated_lux"] for row in rows],
        color="#176d94",
        lw=2,
        label="Integration estimate",
    )
    light.set(
        title=f"Satellite Illuminance replay · {times[0]:%Y-%m-%d}",
        ylabel="Illuminance (lx)",
        ylim=(0, None),
    )
    focus, within = light, rows
    if marker:
        focus = axes[1]
        within = [
            row
            for row in rows
            if marker - timedelta(minutes=15)
            <= row["time"]
            <= marker + timedelta(minutes=35)
        ]
        focus_times = [row["time"] for row in within]
        focus.plot(
            focus_times,
            [row["estimated_lux"] for row in within],
            color="#176d94",
            lw=2,
            label="Current handoff",
        )
        focus.set(ylabel="Illuminance (lx)", ylim=(0, None), title="Handoff detail")
    for duration in args.compare_minutes:
        focus.plot(
            [row["time"] for row in within],
            [row[f"lux_{duration}min_blend"] for row in within],
            lw=1.4,
            alpha=0.85,
            label=f"{duration} minutes",
        )
    light.legend(loc="upper left", frameon=False)
    if marker:
        focus.legend(loc="upper left", frameon=False, ncols=2)
    providers.plot(
        times,
        [row["mask_weight"] for row in rows],
        color="#5e4592",
        label="Infrared mask",
    )
    providers.plot(
        times,
        [row["daytime_cod_weight"] for row in rows],
        color="#197147",
        label="Daytime COD",
    )
    providers.set(ylabel="Blend weight", ylim=(-0.05, 1.08), xlabel=str(args.zone))
    providers.legend(loc="upper left", frameon=False, ncols=2)
    for ax in axes:
        ax.grid(alpha=0.18)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=args.zone))
        if marker is not None:
            ax.axvline(marker, color="#9b4f45", linestyle=":", zorder=0)
    if marker is not None:
        light.text(
            marker,
            0.96,
            f" {args.mark:%H:%M}",
            transform=light.get_xaxis_transform(),
            color="#78382f",
            va="top",
        )
    fig.savefig(output, dpi=170)
    plt.close(fig)


async def main(args: argparse.Namespace) -> None:
    now = datetime.now(args.zone).replace(second=0, microsecond=0)
    start = datetime.combine(args.date, args.start, args.zone)
    default_end = (
        now
        if args.date == now.date()
        else datetime.combine(args.date, time(12), args.zone)
    )
    end = datetime.combine(args.date, args.end, args.zone) if args.end else default_end
    if not start < end <= now:
        raise SystemExit(
            "The replay window must start before its end and use past times."
        )
    with TemporaryDirectory() as directory:
        hass = HomeAssistant(directory)
        hass.config.latitude, hass.config.longitude, hass.config.elevation = (
            args.latitude,
            args.longitude,
            args.elevation,
        )
        async with ClientSession() as session:
            client = ArchiveClient(session)
            with patch.object(
                integration, "async_get_clientsession", return_value=session
            ):
                rows = await replay(
                    hass,
                    args,
                    client,
                    start.astimezone(UTC),
                    end.astimezone(UTC),
                    integration._COD_TRANSITION,
                )
                for duration in args.compare_minutes:
                    variant = await replay(
                        hass,
                        args,
                        client,
                        start.astimezone(UTC),
                        end.astimezone(UTC),
                        timedelta(minutes=duration),
                    )
                    for row, alternate in zip(rows, variant, strict=True):
                        row[f"lux_{duration}min_blend"] = alternate["estimated_lux"]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.with_suffix(".csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    chart(args.output.with_suffix(".png"), rows, args)
    print(
        f"Wrote {len(rows)} minutes to {args.output.with_suffix('.csv')} and {args.output.with_suffix('.png')}"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fitted",
        action="store_true",
        help="Include the production fitted twilight model",
    )
    parser.add_argument("--latitude", type=float, required=True)
    parser.add_argument("--longitude", type=float, required=True)
    parser.add_argument(
        "--elevation",
        type=float,
        required=True,
        help="Home Assistant elevation in meters",
    )
    parser.add_argument(
        "--zone",
        type=ZoneInfo,
        required=True,
        help="IANA zone, such as America/New_York",
    )
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--start", type=time.fromisoformat, default=time(6))
    parser.add_argument(
        "--end",
        type=time.fromisoformat,
        help="Defaults to now today or noon for past days",
    )
    parser.add_argument("--radius", type=float, default=DEFAULT_RADIUS)
    parser.add_argument("--smoothing", type=int, default=DEFAULT_SMOOTHING)
    parser.add_argument(
        "--poll-offset",
        type=int,
        choices=range(5),
        default=0,
        help="Minute offset within each five-minute interval",
    )
    parser.add_argument("--compare-minutes", type=int, nargs="*", default=[])
    parser.add_argument(
        "--mark", type=time.fromisoformat, help="Optional local time marker"
    )
    parser.add_argument(
        "--output", required=True, type=Path, help="Output path without extension"
    )
    args = parser.parse_args()
    if not (-90 <= args.latitude <= 90 and -180 <= args.longitude <= 180):
        parser.error("Latitude and longitude are out of range.")
    if not (2 <= args.radius <= 50 and 0 <= args.smoothing <= 120):
        parser.error("Radius must be 2–50 km and smoothing 0–120 minutes.")
    if any(duration <= 0 for duration in args.compare_minutes):
        parser.error("Comparison durations must be positive.")
    if any(
        value is not None and (value.tzinfo or value.second or value.microsecond)
        for value in (args.start, args.end, args.mark)
    ):
        parser.error("Enter start, end and marker as local HH:MM values.")
    return args


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main(parse_args()))
