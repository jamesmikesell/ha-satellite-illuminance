"""Collocate GOES CONUS cloud products with ground observation windows."""

import csv
import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree

import h5py
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from custom_components.satellite_illuminance import goes

PRODUCTS = goes.TWILIGHT_PRODUCTS
MAX_AGE = goes.TWILIGHT_SCAN_AGE
FEATURES = (
    "cloud_fraction",
    "mask_valid_fraction",
    "cod_day_raw",
    "cod_day_qc",
    "cod_night_raw",
    "cod_night_qc",
    "cod_nonconvergent_fraction",
    "cod_twilight_fraction",
    "cod_above_bound_fraction",
    "cloud_height_km",
    *(field + suffix for field in PRODUCTS for suffix in ("_scan", "_age_min")),
)


def session():
    client = requests.Session()
    client.mount(
        "https://",
        HTTPAdapter(
            max_retries=Retry(
                total=2,
                backoff_factor=0.5,
                status_forcelist=(429, 500, 502, 503, 504),
            )
        ),
    )
    return client


def _timestamp(value: str) -> datetime:
    return datetime.strptime(value[:13], "%Y%j%H%M%S").replace(tzinfo=UTC)


def _listing(satellite: int, product: str, hour: str):
    base = f"https://noaa-goes{satellite}.s3.amazonaws.com/"
    with session() as client:
        response = client.get(
            base,
            params={
                "list-type": "2",
                "prefix": f"ABI-L2-{product}/{hour}/",
            },
            timeout=30,
        )
        response.raise_for_status()
    root = ElementTree.fromstring(response.content)
    result = []
    for node in root.findall("s3:Contents/s3:Key", goes.NS):
        key = node.text
        scan = goes.SCAN.search(key)
        if scan is not None:
            result.append(
                (_timestamp(scan[2]), _timestamp(key.rsplit("_c", 1)[1]), base + key)
            )
    return result


def _scene(job, radius: float, cache: Path):
    (product, observed, url), rows = job
    cachefile = cache / (url.rsplit("/", 1)[-1] + f".{radius:g}.json")
    features = json.loads(cachefile.read_text()) if cachefile.exists() else {}
    missing = {}
    for row in rows:
        if row["station"] not in features:
            missing[row["station"]] = {
                key: row[key] for key in ("station", "latitude", "longitude")
            }
    if missing:
        with session() as client:
            response = client.get(url, timeout=60)
            response.raise_for_status()
        with h5py.File(BytesIO(response.content)) as scene:
            goes.sample_twilight_grid(product, scene, list(missing.values()), radius)
        for station, result in missing.items():
            features[station] = {
                key: value for key, value in result.items() if key in FEATURES
            }
        temporary = cachefile.with_suffix(".tmp")
        temporary.write_text(json.dumps(features))
        temporary.replace(cachefile)
    for row in rows:
        row.update(features[row["station"]])
        row[product + "_scan"] = url.rsplit("/", 1)[-1]
        row[product + "_age_min"] = round(
            (datetime.fromisoformat(row["time_utc"]) - observed).total_seconds() / 60, 2
        )


def collect_satellite(ground: Path, output: Path, radius: float, workers: int) -> None:
    with ground.open() as handle:
        rows = list(csv.DictReader(handle))
    cache = output.parent / "scene-cache"
    cache.mkdir(exist_ok=True)
    groups = defaultdict(list)
    for row in rows:
        groups[(int(row["satellite"]), datetime.fromisoformat(row["time_utc"]))].append(
            row
        )

    def hours(when):
        return {timestamp.strftime("%Y/%j/%H") for timestamp in (when, when - MAX_AGE)}

    jobs = {
        (sat, product, hour)
        for sat, target in groups
        for product in PRODUCTS
        for hour in hours(target)
    }
    scenes = defaultdict(list)
    failures = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        listings = {pool.submit(_listing, *job): job for job in jobs}
        found = {}
        for future in as_completed(listings):
            job = listings[future]
            try:
                found[job] = future.result()
            except (
                requests.RequestException,
                ElementTree.ParseError,
                ValueError,
            ) as error:
                failures.append(f"{job}: {error}")
        for (sat, when), station_rows in groups.items():
            for product in PRODUCTS:
                available = [
                    item
                    for hour in hours(when)
                    for item in found.get((sat, product, hour), ())
                    if when - MAX_AGE <= item[0] <= when and item[1] <= when
                ]
                if available:
                    observed, _, url = max(available)
                    scenes[product, observed, url].extend(station_rows)
        print(
            f"Satellite: {len(scenes)} scenes for {len(rows)} ground records",
            flush=True,
        )
        scans = {
            pool.submit(_scene, job, radius, cache): job[0][2] for job in scenes.items()
        }
        for index, future in enumerate(as_completed(scans), 1):
            try:
                future.result()
            except (requests.RequestException, OSError, KeyError, ValueError) as error:
                failures.append(f"{scans[future]}: {error}")
            if index % 100 == 0 or index == len(scans):
                print(f"Processed {index}/{len(scans)} scenes", flush=True)
    with output.open("w", newline="") as handle:
        # Preserve the ground column order and provide explicit columns for missing features.
        ground_columns = [key for key in rows[0] if key not in FEATURES]
        writer = csv.DictWriter(handle, fieldnames=[*ground_columns, *FEATURES])
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {output}; {len(failures)} failed listings or scenes", flush=True)
    (output.parent / "satellite-errors.json").write_text(json.dumps(failures, indent=2))
