"""Fetch quality-controlled NOAA USCRN global horizontal irradiance."""

import csv
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from pathlib import Path

import requests
from astral import Observer
from astral.sun import elevation

from custom_components.satellite_illuminance.goes import sectors
from custom_components.satellite_illuminance.model import clear_sky_lux

ROOT = "https://www.ncei.noaa.gov/pub/data/uscrn/products"
HALF_INTERVAL = timedelta(minutes=2, seconds=30)
FILE = re.compile(r'href="(CRNS0101-05-\d{4}-[^"]+\.txt)"')


def station_files(start: date, end: date):
    response = requests.get(f"{ROOT}/stations.tsv", timeout=30)
    response.raise_for_status()
    stations = {}
    for row in csv.DictReader(StringIO(response.text), delimiter="\t"):
        if row["NETWORK"] != "USCRN" or row["OPERATION"] != "Operational":
            continue
        try:
            lat, lon, altitude = (
                float(row[key]) for key in ("LATITUDE", "LONGITUDE", "ELEVATION")
            )
        except ValueError:
            continue
        if not (24 <= lat <= 50 and -125 <= lon <= -66):
            continue
        source = next((s for s in sectors(lat, lon) if s.name == "C"), None)
        if source is None:
            continue
        name = "_".join(
            " ".join((row["STATE"], row["LOCATION"], row["VECTOR"])).split()
        )
        stations[name.casefold()] = (
            row["WBAN"],
            lat,
            lon,
            altitude * 0.3048,
            source.satellite,
        )
    for year in range(start.year, (end + timedelta(days=1)).year + 1):
        url = f"{ROOT}/subhourly01/{year}/"
        listing = requests.get(url, timeout=30)
        listing.raise_for_status()
        for filename in sorted(set(FILE.findall(listing.text))):
            name = filename.split("-", 3)[3][:-4]
            if name.casefold() in stations:
                yield url + filename, name, stations[name.casefold()]


def read_ground(job, start: date, end: date, cadence: int):
    url, name, (wban, lat, lon, altitude, satellite) = job
    # Start with a recent slice of the annual file and enlarge it for older runs.
    size = 350_000
    while True:
        with requests.get(
            url, headers={"Range": f"bytes=-{size}"}, timeout=60
        ) as response:
            response.raise_for_status()
            text = response.text
            content_range = response.headers.get("Content-Range", "")
        lines = text.splitlines()
        if content_range and not content_range.startswith("bytes 0-"):
            lines = lines[1:]
            if lines and lines[0].split()[3] > start.strftime("%Y%m%d"):
                size *= 4
                continue
        break

    observer = Observer(lat, lon)
    first, last = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    records = []
    for line in lines:
        values = line.split()
        if (
            len(values) < 12
            or values[0] != wban
            or not first <= values[3] <= last
            or int(values[2]) % 100 % cadence
            or values[11] != "0"
        ):
            continue
        ghi = float(values[10])
        if ghi < 0:
            continue
        midpoint = (
            datetime.strptime(values[1] + values[2], "%Y%m%d%H%M").replace(tzinfo=UTC)
            - HALF_INTERVAL
        )
        angle = elevation(observer, midpoint, with_refraction=False)
        if not -6 <= angle < 15:
            continue
        rising = (
            elevation(observer, midpoint + timedelta(minutes=1), with_refraction=False)
            > angle
        )
        records.append(
            {
                "station": name,
                "wban": wban,
                "latitude": lat,
                "longitude": lon,
                "altitude_m": round(altitude, 2),
                "satellite": satellite,
                "time_utc": midpoint.isoformat(),
                "local_date": datetime.strptime(values[3], "%Y%m%d").date().isoformat(),
                "twilight": "dawn" if rising else "dusk",
                "elevation_deg": round(angle, 4),
                "ghi_wm2": ghi,
                "clear_ghi_wm2": clear_sky_lux(angle, altitude, midpoint) / 120,
            }
        )
    return records


def collect_ground(start: date, end: date, cadence: int, output: Path) -> None:
    jobs = list(station_files(start, end))
    rows = []
    failures = []
    with ThreadPoolExecutor(max_workers=16) as pool:
        work = [
            (job[1], pool.submit(read_ground, job, start, end, cadence)) for job in jobs
        ]
        for name, future in work:
            try:
                rows.extend(future.result())
            except (requests.RequestException, ValueError) as error:
                failures.append(f"{name}: {error}")
    if not rows:
        raise RuntimeError("No qualifying USCRN records found")
    with output.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(
        f"Ground: {len(rows)} samples across {len({r['station'] for r in rows})} stations "
        f"({len(jobs)} files queried, {len(failures)} failures)",
        flush=True,
    )
    for failure in failures:
        print(failure, flush=True)
