# Satellite Illuminance

![Satellite Illuminance icon](custom_components/satellite_illuminance/brand/icon.png)

Satellite Illuminance estimates how much outdoor light falls on a horizontal surface at your Home Assistant location. It provides an **Outdoor illuminance** sensor in lux for automations such as turning lights on when clouds darken the afternoon or adjusting blinds as daylight changes.

The integration calculates the Sun’s position from your Home Assistant location and adjusts the daylight estimate using cloud optical depth (COD) and the cloud mask from NOAA’s GOES-East and GOES-West satellites. The cloud mask identifies clear pixels separately from gaps in the COD data.

<!-- ha-marketplace:exclude-start -->
## Installation

Requires Home Assistant 2025.11.0 or later.

[![Open Satellite Illuminance in Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jamesmikesell&repository=ha-satellite-illuminance&category=integration)

On Home Assistant 2026.11 and later, the link opens Marketplace. You can also go to **Settings → Marketplace → Add from link**, enter this repository’s URL, and select **Install**.

On Home Assistant 2025.11 through 2026.10, the link opens HACS if you have it installed. You can also add this repository’s URL in **HACS → Custom repositories** as an **Integration**, then download Satellite Illuminance. Restart Home Assistant after installation.

For manual installation, copy the `custom_components/satellite_illuminance` directory from a release into your Home Assistant configuration’s `custom_components` directory and restart Home Assistant.

<!-- ha-marketplace:exclude-end -->

## Setup and options

After installation, go to **Settings → Devices & services → Add integration → Satellite Illuminance**. The integration uses your Home Assistant latitude, longitude and elevation.

| Setting | Default | Range and behavior |
| --- | --- | --- |
| Cloud sampling radius | 10 km | 2–50 km. Smaller radii react more strongly to nearby cloud changes. Larger radii average over a wider area. |
| Cloud averaging window | 15 min | 0–120 min. Each scan is weighted by the time it was the latest available scan within the trailing window. Weights are recalculated with illuminance about every minute. Set it to 0 to use the latest scan immediately. |
| Startup satellite grace period | 30 min | 0–120 min. After the integration loads, the sensor reports an unknown value while it waits for usable cloud data. The wait ends when cloud data arrives or the timeout expires. Nighttime and locations outside satellite coverage publish immediately. Set it to 0 for immediate clear-sky fallback. |

Change these values from the integration’s **Configure** menu. Home Assistant reloads the integration and the averaging window fills as new scans arrive. The Marketplace handles Python updates and prompts for a Home Assistant restart to apply them.

## Coverage and update timing

- The sensor recalculates solar illuminance about every minute. The integration checks NOAA every five minutes while the Sun is above −6°. The standard calculation uses daytime COD at 8° and above and the infrared-capable GOES cloud mask in between. The public feed typically has five-minute CONUS scans and ten-minute full-disk scans, plus processing and delivery delay.
- The integration prefers CONUS when the location lies inside that sector and uses full-disk imagery where needed. The nominal COD pixel size at the satellite’s subpoint is 2 km for CONUS and 4 km for full disk. Footprints grow toward the edge of the satellite view. If a small sampling circle contains zero pixel centers, the integration uses the closest pixel.
- GOES coverage is regional. The sensor still provides a solar estimate outside coverage or when a usable scan is unavailable. A cloud correction normally expires 30 minutes after the latest accepted scan. When the setting Sun drops below 8°, the integration holds any still-fresh correction and fades it from sunset through the end of civil twilight. [NOAA cloud optical depth retrieval limits](https://www.ncei.noaa.gov/access/metadata/landing-page/bin/iso?id=gov.noaa.ncdc%3AC01508)
- Home Assistant restores recent cloud scans and their original receipt times on restart when the location and sampling radius match. Each history resumes smoothing if its latest scan is still fresh.
- Enable **Daytime cloud cover** and **Infrared cloud cover** on the integration's entity list to graph the two smoothed percentages. The daytime stream uses the cloud mask paired with the daytime optical-depth retrieval. The infrared stream uses the mask-only scans collected in twilight. Both diagnostic sensors are disabled by default and report unknown when their stream has no fresh data or the Sun is at or below −6°.
- Downloads use anonymous HTTPS from [NOAA's public GOES archive on AWS](https://registry.opendata.aws/noaa-goes/). Setup requires no account, email address or API key. Home Assistant reads the relevant portions of the scan files and samples your coordinates locally.

## Sensor attributes

| Attribute | Meaning |
| --- | --- |
| `fitted_model_weight` | Fraction of the lux estimate supplied by the fitted low-sun model, from 0 to 1. |
| `clear_sky_lux` | Solar estimate before the cloud correction. |
| `solar_elevation` | Geometric solar elevation in degrees. |
| `cloud_data_status` | `satellite` when daytime COD is available, `infrared_cloud_mask` when the cloud mask alone drives the correction, `startup_wait` while the startup grace period is withholding the estimate, `waiting_for_scan` when using the clear-sky fallback before a usable scan arrives, `stale` when the last usable daytime scan has aged out, `outside_coverage` beyond usable satellite geometry, and `twilight` or `night` during the darker hours. |
| `cloud_optical_depth` | Smoothed mean dimensionless daytime optical depth, with clear pixels contributing zero. Available when daytime COD is in use. |
| `cloud_fraction` | Smoothed cloudy fraction, including any blend between daytime COD and the infrared cloud mask. |
| `cloud_data_held_for_dusk` | Whether the integration is carrying the last fresh cloud correction through dusk. |
| `infrared_mask_scan_time`, `infrared_mask_weight` | UTC observation time and blend weight of the infrared cloud mask while it contributes. |
| `valid_pixel_fraction` | Fraction of eligible pixels with usable observations in the most recent accepted scan. |
| `satellite`, `satellite_sector`, `satellite_scan_time` | Source and UTC observation time for the most recent accepted scan. |

The cloud and scan attributes describe the standard calculation. The fitted-model weight shows when the fitted estimate contributes. For automations that depend on current cloud data, use `cloud_data_status` to distinguish a satellite-adjusted estimate from the solar baseline.

## How the estimate works

### Fitted low-sun model

Between 0° and 15° solar elevation, Satellite Illuminance blends in a fitted
irradiance model wherever it has a usable GOES CONUS cloud mask. The model
also uses daytime and nighttime optical depth and cloud-top height when
available. New satellite inputs blend in over 15 minutes, and the fitted
weight tapers near 0° and 15°. If the low-sun products become unavailable, the
sensor blends back to its standard calculation. The configured cloud averaging
window continues to govern the standard calculation. The fitted model uses the
15-minute scan blend evaluated in the replay.

The model was fitted against NOAA ground irradiance from 114 stations, with
120 lm/W used to approximate lux. Below the horizon, ground readings were
too coarse to validate the fit, so the sensor continues to use the civil
twilight calculation there. [Research methods and validation](research/twilight/README.md)

### Standard calculation


- **Daylight.** The Ineichen–Perez clear-sky model uses pressure-adjusted Kasten–Young air mass to account for the longer path through the atmosphere near the horizon. The model assumes a Linke turbidity of 3 and converts global horizontal irradiance to lux with a representative luminous efficacy of 120 lm/W. [Clear-sky model reference](https://pvlib-python.readthedocs.io/en/stable/reference/generated/pvlib.clearsky.ineichen.html)
- **Dawn and dusk.** The estimate blends into IALA reference illuminance near the horizon and interpolates the below-horizon values on a logarithmic scale. The daylight cloud correction fades between sunset and the end of civil twilight. Below −18° the solar contribution is treated as zero. [IALA G1038 ambient light guideline](https://academy.iala.int/content/uploads/2017/03/1038-Ed3-Methods-and-Ambient-Light-Levels-for-the-Activation-of-AtoN-lights_December-2016.pdf)
- **Clouds.** Matched NOAA ABI COD and cloud-mask scans supply the valid clear and cloudy samples. The integration requires usable values for at least half the selected pixels. It averages optical depth and cloud fraction over the area and configured time window, then applies a two-stream conservative scattering approximation to the cloudy fraction. It assumes an asymmetry factor of 0.85 and approximates the longer path through clouds at lower solar angles. [NOAA ABI product guide](https://www.ospo.noaa.gov/resources/documents/PUG/GS%20Series%20416-R-PUG-L2%20Plus-0349%20Vol%205%20v3.0%20final.pdf) · [Two-stream transmission equation](https://amt.copernicus.org/articles/16/4975/2023/#section2)
- **Low sun.** At dusk the infrared cloud mask updates cloud coverage while the last fresh daytime COD supplies optical depth. At dawn, or if daytime COD is missing at dusk, the mask alone uses a provisional attenuation of up to 30% for complete cloud cover before the twilight fade. Cloud mask coverage uses the configured time-weighted averaging window, and the return to daytime COD blends over ten minutes. The mask can miss low clouds at night. [NOAA Clear Sky Mask](https://vlab.noaa.gov/web/towr-s/goes-csm)

Accuracy depends on satellite geometry, scan age, retrieval quality and local sky conditions. Broken clouds can make real illuminance change faster than the scan cadence. Terrain, nearby obstructions, local haze, moonlight and artificial light are outside the model.

<!-- ha-marketplace:exclude-start -->
See the [Marketplace publishing guide](MARKETPLACE.md) for release and catalog submission steps.
<!-- ha-marketplace:exclude-end -->

<!-- ha-marketplace:exclude-start -->
## Replay a historical estimate

The replay tool produces a PNG and a minute-by-minute CSV from archived NOAA scans using the integration’s coordinator and model. It uses NOAA file creation times as the earliest possible availability and applies the integration’s five-minute polling and configured smoothing. Exact Home Assistant values can differ with poll timing, network delivery, elevation, and settings.

Run from the repository root in a Python 3.14 virtual environment with `homeassistant==2026.11.0`, `h5py==3.16.0`, and `matplotlib` installed. Substitute your Home Assistant location and elevation.

```bash
python -m scripts.replay_illuminance \
  --latitude 40.7 --longitude -80.1 --elevation 340 \
  --zone America/New_York --date 2026-11-30 \
  --start 06:30 --end 09:59 --mark 08:30 \
  --compare-minutes 5 20 30 \
  --output replay-output/morning
```

Omit `--end` to replay through the current minute for today or through noon for a past date. Use `--poll-offset` to shift the simulated five-minute schedule. The comparison durations vary the dawn handoff only. See the [research and validation notes](docs/illuminance-validation.md) for the November 30 investigation.
<!-- ha-marketplace:exclude-end -->
