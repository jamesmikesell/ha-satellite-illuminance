"""Fetch and sample NOAA GOES ABI COD and cloud mask scenes."""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import RawIOBase
from math import asin, atan2, cos, hypot, radians, sin
from time import monotonic
from typing import Any
from xml.etree import ElementTree

import h5py
import numpy as np
from aiohttp import ClientError, ClientSession, ClientTimeout
from astral import Observer
from astral.sun import elevation
from requests import Session

from .const import MAX_CLOUD_AGE_MINUTES, MIN_COD_SOLAR_ELEVATION

EARTH_RADIUS = 6371.0
MAJOR = 6378137.0
MINOR = 6356752.31414
HEIGHT = 35786023.0
NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
SCAN = re.compile(r"_s(\d{14})_e(\d{14})_")
TIMEOUT = ClientTimeout(total=45, connect=10)
BLOCK_SIZE = 64 * 1024


@dataclass(frozen=True)
class SceneFile:
    """An object in the public satellite archive."""

    key: str
    size: int


class SceneReader(RawIOBase):
    """Read only HDF5 metadata and chunks needed for the local grid window."""

    def __init__(self, session: Session, url: str, size: int, deadline: float) -> None:
        self.session = session
        self.url = url
        self.size = size
        self.deadline = deadline
        self.position = 0
        self.blocks: dict[int, bytes] = {}

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = 0) -> int:
        base = (0, self.position, self.size)[whence]
        self.position = base + offset
        return self.position

    def readinto(self, buffer: bytearray) -> int:
        length = max(0, min(len(buffer), self.size - self.position))
        copied = 0
        while copied < length:
            block, offset = divmod(self.position, BLOCK_SIZE)
            if block not in self.blocks:
                start = block * BLOCK_SIZE
                end = min(start + BLOCK_SIZE, self.size) - 1
                remaining = self.deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("Timed out reading NOAA scene")
                with self.session.get(
                    self.url,
                    headers={"Range": f"bytes={start}-{end}"},
                    timeout=min(8, remaining),
                    stream=True,
                ) as response:
                    if (
                        response.status_code != 206
                        or response.headers.get("Content-Range")
                        != f"bytes {start}-{end}/{self.size}"
                    ):
                        raise OSError("NOAA did not return the requested byte range")
                    self.blocks[block] = response.content
                if len(self.blocks[block]) != end - start + 1:
                    raise OSError("NOAA returned an incomplete byte range")
            count = min(length - copied, BLOCK_SIZE - offset)
            buffer[copied : copied + count] = self.blocks[block][
                offset : offset + count
            ]
            copied += count
            self.position += count
        return copied


@dataclass(frozen=True)
class Sector:
    """A GOES satellite and scan sector."""

    satellite: int
    longitude: float
    name: str

    @property
    def url(self) -> str:
        return f"https://noaa-goes{self.satellite}.s3.amazonaws.com/"


@dataclass(frozen=True)
class Observation:
    """Quality-screened area means for a single scan."""

    observed: datetime
    depth: float
    cloud_fraction: float
    valid_fraction: float
    source: Sector


def scan_angles(
    latitude: float, longitude: float, origin: float
) -> tuple[float, float] | None:
    """Project a surface point onto ABI's fixed grid if the satellite sees it."""
    lat, lon = radians(latitude), radians(longitude - origin)
    ratio = (MINOR / MAJOR) ** 2
    normal = MAJOR / (cos(lat) ** 2 + ratio * sin(lat) ** 2) ** 0.5
    px = normal * cos(lat) * cos(lon)
    py = normal * cos(lat) * sin(lon)
    pz = normal * ratio * sin(lat)
    sx = HEIGHT + MAJOR - px
    if px * sx - py**2 - pz**2 / ratio <= 0:
        return None
    return asin(py / hypot(sx, py, pz)), atan2(pz, sx)


def sectors(latitude: float, longitude: float) -> list[Sector]:
    """Prefer the better viewing angle within each resolution."""
    satellites = sorted(
        [(19, -75.0), (18, -137.0)],
        key=lambda item: abs((longitude - item[1] + 180) % 360 - 180),
    )
    conus, full_disk = [], []
    for satellite, origin in satellites:
        angles = scan_angles(latitude, longitude, origin)
        if angles is None:
            continue
        x, y = angles
        left, right = (-0.10136, 0.03864) if satellite == 19 else (-0.07, 0.07)
        if left <= x <= right and 0.04424 <= y <= 0.12824:
            conus.append(Sector(satellite, origin, "C"))
        full_disk.append(Sector(satellite, origin, "F"))
    return conus + full_disk


def _scalar(dataset: h5py.Dataset, name: str) -> float:
    return float(np.asarray(dataset.attrs[name]).item())


def _axis(dataset: h5py.Dataset) -> np.ndarray:
    return dataset[:] * _scalar(dataset, "scale_factor") + _scalar(
        dataset, "add_offset"
    )


def _window(axis: np.ndarray, center: float, half_width: float) -> slice:
    indices = np.flatnonzero(
        np.abs(axis - center) <= half_width + abs(axis[1] - axis[0])
    )
    return slice(int(indices[0]), int(indices[-1]) + 1) if indices.size else slice(0, 0)


def _distance(
    x: np.ndarray, y: np.ndarray, latitude: float, longitude: float, origin: float
) -> np.ndarray:
    """Inverse ABI fixed-grid projection, followed by great-circle distance."""
    sx, cx = np.sin(x), np.cos(x)
    sy, cy = np.sin(y), np.cos(y)
    ratio = (MAJOR / MINOR) ** 2
    height = HEIGHT + MAJOR
    a = sx**2 + cx**2 * (cy**2 + ratio * sy**2)
    b = -2 * height * cx * cy
    discriminant = b**2 - 4 * a * (height**2 - MAJOR**2)
    distance = (-b - np.sqrt(np.where(discriminant >= 0, discriminant, np.nan))) / (
        2 * a
    )
    px = height - distance * cx * cy
    py = distance * sx
    pz = distance * cx * sy
    lat = np.arctan2(ratio * pz, np.hypot(px, py))
    lon = radians(origin) + np.arctan2(py, px)
    arc = np.sin((lat - radians(latitude)) / 2) ** 2 + (
        cos(radians(latitude))
        * np.cos(lat)
        * np.sin((lon - radians(longitude)) / 2) ** 2
    )
    return 2 * EARTH_RADIUS * np.arcsin(np.sqrt(np.clip(arc, 0, 1)))


def _nearest(axis: np.ndarray, points: np.ndarray) -> np.ndarray:
    # ABI axes are uniformly spaced and can be ascending or descending.
    return (
        np.rint((points - axis[0]) / (axis[1] - axis[0]))
        .astype(int)
        .clip(0, len(axis) - 1)
    )


def sample(
    cod_file: RawIOBase,
    mask_file: RawIOBase,
    source: Sector,
    observed: datetime,
    latitude: float,
    longitude: float,
    radius: float,
) -> Observation | None:
    """Read only the local grid window and combine matching COD and ACM pixels."""
    with h5py.File(cod_file) as cod, h5py.File(mask_file) as mask:
        origin = _scalar(
            cod["goes_imager_projection"], "longitude_of_projection_origin"
        )
        center = scan_angles(latitude, longitude, origin)
        if center is None:
            return None
        x, y = _axis(cod["x"]), _axis(cod["y"])
        if any(
            point < axis.min() - abs(axis[1] - axis[0]) / 2
            or point > axis.max() + abs(axis[1] - axis[0]) / 2
            for axis, point in zip((x, y), center, strict=True)
        ):
            return None
        width = 1.1 * radius * 1000 / HEIGHT
        cols, rows = _window(x, center[0], width), _window(y, center[1], width)
        x, y = x[cols], y[rows]
        if not x.size or not y.size:
            return None
        distance = _distance(x[None, :], y[:, None], latitude, longitude, origin)
        inside = distance <= radius
        if not inside.any():
            # The requested disk can be smaller than an off-nadir footprint.
            if not np.isfinite(distance).any():
                return None
            inside.flat[np.nanargmin(distance)] = True

        mask_x, mask_y = _nearest(_axis(mask["x"]), x), _nearest(_axis(mask["y"]), y)
        mask_cols = slice(int(mask_x.min()), int(mask_x.max()) + 1)
        mask_rows = slice(int(mask_y.min()), int(mask_y.max()) + 1)
        indices = np.ix_(mask_y - mask_rows.start, mask_x - mask_cols.start)
        classes = mask["ACM"][mask_rows, mask_cols][indices]
        mask_quality = mask["DQF"][mask_rows, mask_cols][indices]
        clear = (classes <= 1) & (mask_quality == 0)
        cloudy = np.isin(classes, (2, 3)) & (mask_quality == 0)
        dataset = cod["COD"]
        raw = dataset[rows, cols]
        quality = cod["DQF"][rows, cols]
        # DQF bits for no daytime retrieval, snow/ice, or glint.
        # Other degraded retrievals can carry useful thin/thick bounds.
        rejected = 1 | 8 | 64
        minimum, maximum = dataset.attrs["valid_range"]
        retrieved = (
            cloudy & (raw >= minimum) & (raw <= maximum) & ((quality & rejected) == 0)
        )
        valid = inside & (clear | retrieved)
        count = int(np.count_nonzero(valid))
        valid_fraction = count / int(np.count_nonzero(inside))
        if valid_fraction < 0.5:
            return None
        values = raw[inside & retrieved] * _scalar(dataset, "scale_factor") + _scalar(
            dataset, "add_offset"
        )
        return Observation(
            observed,
            float(values.sum() / count),
            len(values) / count,
            valid_fraction,
            source,
        )


def _sample_remote(
    cod: SceneFile,
    mask: SceneFile,
    source: Sector,
    observed: datetime,
    latitude: float,
    longitude: float,
    radius: float,
) -> Observation | None:
    deadline = monotonic() + 45
    with (
        Session() as session,
        SceneReader(session, source.url + cod.key, cod.size, deadline) as cod_file,
        SceneReader(session, source.url + mask.key, mask.size, deadline) as mask_file,
    ):
        return sample(
            cod_file, mask_file, source, observed, latitude, longitude, radius
        )


class GoesClient:
    """Find matching scans from the public GOES buckets."""

    def __init__(self, session: ClientSession, executor: Callable[..., Any]) -> None:
        self.session = session
        self.executor = executor
        self.checked: dict[Sector, str] = {}

    async def _get(self, url: str, **kwargs: Any) -> bytes:
        async with self.session.get(url, timeout=TIMEOUT, **kwargs) as response:
            response.raise_for_status()
            return await response.read()

    async def _files(self, source: Sector, prefix: str) -> list[SceneFile]:
        body = await self._get(source.url, params={"list-type": "2", "prefix": prefix})
        root = ElementTree.fromstring(body)
        return [
            SceneFile(key, int(size))
            for item in root.findall("s3:Contents", NS)
            if (key := item.findtext("s3:Key", namespaces=NS))
            and (size := item.findtext("s3:Size", namespaces=NS))
        ]

    async def latest(
        self,
        now: datetime,
        latitude: float,
        longitude: float,
        radius: float,
        previous: Observation | None,
    ) -> Observation | None:
        """Try CONUS first, then full disk, keeping a newer good scan if present."""
        cutoff = now - timedelta(minutes=MAX_CLOUD_AGE_MINUTES)
        hours = {time.strftime("%Y/%j/%H") for time in (now, cutoff)}
        error = None
        for source in sectors(latitude, longitude):
            if (
                previous is not None
                and previous.source == source
                and previous.observed >= cutoff
            ):
                cutoff_for_source = previous.observed
            else:
                cutoff_for_source = cutoff
            try:
                groups = await asyncio.gather(
                    *(
                        self._files(source, f"ABI-L2-COD{source.name}/{hour}/")
                        for hour in sorted(hours)
                    )
                )
                for cod in sorted(
                    (file for group in groups for file in group),
                    key=lambda file: file.key,
                    reverse=True,
                ):
                    key = cod.key
                    match = SCAN.search(key)
                    if match is None:
                        continue
                    observed = datetime.strptime(match[2][:13], "%Y%j%H%M%S").replace(
                        tzinfo=now.tzinfo
                    )
                    if observed > now:
                        continue
                    if observed <= cutoff_for_source or key <= self.checked.get(
                        source, ""
                    ):
                        break
                    if previous is not None and observed <= previous.observed:
                        break
                    prefix = key.split("_e", 1)[0].replace(
                        f"COD{source.name}", f"ACM{source.name}"
                    )
                    if (
                        elevation(
                            Observer(latitude, longitude),
                            observed,
                            with_refraction=False,
                        )
                        < MIN_COD_SOLAR_ELEVATION
                    ):
                        continue
                    masks = await self._files(source, prefix)
                    if not masks:
                        continue
                    mask = max(masks, key=lambda file: file.key)
                    observation = await self.executor(
                        _sample_remote,
                        cod,
                        mask,
                        source,
                        observed,
                        latitude,
                        longitude,
                        radius,
                    )
                    self.checked[source] = key
                    if observation is not None:
                        return observation
                    break
            except (
                ClientError,
                TimeoutError,
                ElementTree.ParseError,
                OSError,
                KeyError,
                ValueError,
            ) as err:
                error = err
            if (
                previous is not None
                and previous.source == source
                and previous.observed >= cutoff
            ):
                return None
        if error is not None:
            raise error
        return None
