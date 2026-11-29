# Satellite Illuminance

![Satellite Illuminance icon](custom_components/satellite_illuminance/brand/icon.png)

Satellite Illuminance estimates how much outdoor light falls on a horizontal surface at your Home Assistant location. It provides an **Outdoor illuminance** sensor in lux for automations such as turning lights on when clouds darken the afternoon or adjusting blinds as daylight changes.

The integration calculates the Sun’s position from your Home Assistant location and adjusts the daylight estimate using cloud optical depth (COD) and the cloud mask from NOAA’s GOES-East and GOES-West satellites. The cloud mask identifies clear pixels separately from gaps in the COD data.

<!-- ha-marketplace:exclude-start -->
## Installation

Requires Home Assistant 2026.11 or later.

[![Open Satellite Illuminance in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=jamesmikesell&repository=ha-satellite-illuminance&category=integration)

You can also go to **Settings → Marketplace → Add from link** and enter the URL of this GitHub repository. Select **Install**.

For manual installation, copy the `custom_components/satellite_illuminance` directory from a release into your Home Assistant configuration’s `custom_components` directory and restart Home Assistant.

<!-- ha-marketplace:exclude-end -->

## Setup and options

After installation, go to **Settings → Devices & services → Add integration → Satellite Illuminance**. The integration uses your Home Assistant latitude, longitude and elevation.

| Setting | Default | Range and behavior |
| --- | --- | --- |
| Cloud sampling radius | 10 km | 2–50 km. Smaller radii react more strongly to nearby cloud changes. Larger radii average over a wider area. |
| Cloud averaging window | 15 min | 0–120 min. The mean uses accepted observations in the trailing window ending at the latest accepted scan. Set it to 0 to use just that scan. |

Change these values from the integration’s **Configure** menu. Home Assistant reloads the integration and the averaging window fills as new scans arrive. The Marketplace handles Python updates and prompts for a Home Assistant restart to apply them.

## Coverage and update timing

- The sensor recalculates solar illuminance about every minute. The integration checks for new cloud scans every five minutes when the Sun is at least 8° above the horizon. The public feed typically has five-minute CONUS scans and ten-minute full-disk scans, plus processing and delivery delay.
- The integration prefers CONUS when the location lies inside that sector and uses full-disk imagery where needed. The nominal COD pixel size at the satellite’s subpoint is 2 km for CONUS and 4 km for full disk. Footprints grow toward the edge of the satellite view. If a small sampling circle contains zero pixel centers, the integration uses the closest pixel.
- GOES coverage is regional. The sensor still provides a solar estimate outside coverage or when a usable scan is unavailable. A cloud correction normally expires 30 minutes after the latest accepted scan. When the setting Sun drops below 8°, the integration holds any still-fresh correction and fades it from sunset through the end of civil twilight. [NOAA cloud optical depth retrieval limits](https://www.ncei.noaa.gov/access/metadata/landing-page/bin/iso?id=gov.noaa.ncdc%3AC01508)
- Downloads use anonymous HTTPS from [NOAA's public GOES archive on AWS](https://registry.opendata.aws/noaa-goes/). Setup requires no account, email address or API key. Home Assistant reads the relevant portions of the scan files and samples your coordinates locally.

## Sensor attributes

| Attribute | Meaning |
| --- | --- |
| `clear_sky_lux` | Solar estimate before the cloud correction. |
| `solar_elevation` | Geometric solar elevation in degrees. |
| `cloud_data_status` | `satellite` when a scan contributes, `waiting_for_scan` before a usable scan arrives, `stale` when the last usable scan has aged out, `outside_coverage` beyond usable satellite geometry, and `twilight` or `night` during the darker hours. |
| `cloud_optical_depth` | Smoothed mean dimensionless optical depth, with clear pixels contributing zero. |
| `cloud_fraction` | Smoothed fraction of valid sampled pixels classified as cloudy. |
| `cloud_data_held_for_dusk` | Whether the integration is carrying the last fresh cloud correction through dusk. |
| `valid_pixel_fraction` | Fraction of eligible pixels with usable observations in the most recent accepted scan. |
| `satellite`, `satellite_sector`, `satellite_scan_time` | Source and UTC observation time for the most recent accepted scan. |

The cloud and scan attributes appear when the satellite correction is active. For automations that depend on current cloud data, use `cloud_data_status` to distinguish a satellite-adjusted estimate from the solar baseline.

## How the estimate works

- **Daylight.** The Ineichen–Perez clear-sky model uses pressure-adjusted Kasten–Young air mass to account for the longer path through the atmosphere near the horizon. The model assumes a Linke turbidity of 3 and converts global horizontal irradiance to lux with a representative luminous efficacy of 120 lm/W. [Clear-sky model reference](https://pvlib-python.readthedocs.io/en/stable/reference/generated/pvlib.clearsky.ineichen.html)
- **Dawn and dusk.** The estimate blends into IALA reference illuminance near the horizon and interpolates the below-horizon values on a logarithmic scale. The daylight cloud correction fades between sunset and the end of civil twilight. Below −18° the solar contribution is treated as zero. [IALA G1038 ambient light guideline](https://academy.iala.int/content/uploads/2017/03/1038-Ed3-Methods-and-Ambient-Light-Levels-for-the-Activation-of-AtoN-lights_December-2016.pdf)
- **Clouds.** Matched NOAA ABI COD and cloud-mask scans supply the valid clear and cloudy samples. The integration requires usable values for at least half the selected pixels. It averages optical depth and cloud fraction over the area and configured time window, then applies a two-stream conservative scattering approximation to the cloudy fraction. It assumes an asymmetry factor of 0.85 and approximates the longer path through clouds at lower solar angles. [NOAA ABI product guide](https://www.ospo.noaa.gov/resources/documents/PUG/GS%20Series%20416-R-PUG-L2%20Plus-0349%20Vol%205%20v3.0%20final.pdf) · [Two-stream transmission equation](https://amt.copernicus.org/articles/16/4975/2023/#section2)

Accuracy depends on satellite geometry, scan age, retrieval quality and local sky conditions. Broken clouds can make real illuminance change faster than the scan cadence. Terrain, nearby obstructions, local haze, moonlight and artificial light are outside the model.

<!-- ha-marketplace:exclude-start -->
See the [Marketplace publishing guide](MARKETPLACE.md) for release and catalog submission steps.
<!-- ha-marketplace:exclude-end -->
