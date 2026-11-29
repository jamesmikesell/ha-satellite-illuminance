"""Estimate horizontal solar illuminance under clear and cloudy skies."""

from datetime import datetime
from itertools import pairwise
from math import cos, exp, log, pi, radians, sin

# IALA G1038 reference levels in lux, interpolated in log space.
CIVIL_TWILIGHT_LUX = 3.4
HORIZON_LUX = 732
TWILIGHT = (
    (-18, 0.000651),
    (-12, 0.00831),
    (-6, CIVIL_TWILIGHT_LUX),
    (-5, 10.8),
    (-0.8, 453),
    (-0.25, 600),
    (0, HORIZON_LUX),
)


def _twilight_lux(elevation: float) -> float:
    for (left, low), (right, high) in pairwise(TWILIGHT):
        if elevation <= right:
            return exp(
                log(low) + (log(high) - log(low)) * (elevation - left) / (right - left)
            )
    return HORIZON_LUX


def clear_sky_lux(elevation: float, altitude: float, now: datetime) -> float:
    """Combine reference twilight illuminance with Ineichen–Perez daylight."""
    if elevation < -18:
        return 0.0
    if elevation <= 0:
        return _twilight_lux(elevation)
    altitude = min(9000, max(-500, altitude))
    mu = sin(radians(elevation))
    # Kasten–Young relative air mass, corrected for standard local pressure.
    air_mass = (1 - 2.25577e-5 * altitude) ** 5.25588 / (
        mu + 0.50572 * (elevation + 6.07995) ** -1.6364
    )
    fh1, fh2 = exp(-altitude / 8000), exp(-altitude / 1250)
    cg1, cg2 = 0.868 + 5.09e-5 * altitude, 0.0387 + 3.92e-5 * altitude
    extra = 1361 * (1 + 0.033 * cos(2 * pi * now.timetuple().tm_yday / 365.25))
    # Representative Linke turbidity of 3 and global luminous efficacy of 120 lm/W.
    daylight = 120 * cg1 * extra * mu * exp(-cg2 * air_mass * (fh1 + 2 * fh2))
    # Blend the empirical near-horizon curve into the clear-sky model by 5 degrees.
    weight = min(1.0, elevation / 5)
    return (1 - weight) * (
        HORIZON_LUX + (4760 - HORIZON_LUX) * weight
    ) + weight * daylight


def cloud_transmission(elevation: float, depth: float, cloud_fraction: float) -> float:
    """Apply a conservative two-stream approximation to the cloudy fraction."""
    # The disk-mean COD includes zero-depth clear pixels. Recover cloudy COD
    # before converting it to transmission, which is nonlinear in optical depth.
    if not cloud_fraction:
        return 1.0
    cloudy_depth = depth / cloud_fraction
    # Approximate slant path for daylight, limiting it in the near-horizon
    # diffuse regime.
    path_cosine = max(0.35, sin(radians(elevation)))
    cloudy_transmission = 1 / (1 + (1 - 0.85) * cloudy_depth / path_cosine)
    return 1 - cloud_fraction * (1 - cloudy_transmission)


def fade_cloud_transmission(elevation: float, transmission: float) -> float:
    """Apply the civil-twilight fade to a cloud transmission factor."""
    if elevation <= -6:
        return 1.0
    if elevation >= 0:
        return transmission
    # Fade in log-lux space so a fixed cloud correction dims continuously
    # from its sunset value to the clear-sky end of civil twilight.
    weight = log(_twilight_lux(elevation) / CIVIL_TWILIGHT_LUX) / log(
        HORIZON_LUX / CIVIL_TWILIGHT_LUX
    )
    return transmission**weight
