"""Satellite Illuminance defaults."""

DOMAIN = "satellite_illuminance"
CONF_RADIUS = "radius_km"
CONF_SMOOTHING = "smoothing_minutes"
CONF_STARTUP_GRACE = "startup_grace_minutes"
DEFAULT_RADIUS = 10
DEFAULT_SMOOTHING = 15
DEFAULT_STARTUP_GRACE = 30
MAX_CLOUD_AGE_MINUTES = 30
# NOAA transitions from daytime COD retrieval at 82° solar zenith.
MIN_COD_SOLAR_ELEVATION = 8
