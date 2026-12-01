# Satellite Illuminance

![Satellite Illuminance icon](custom_components/satellite_illuminance/brand/icon.png)

Turn on the porch lights when it actually gets dark. On a clear evening, that might be around sunset. When storm clouds roll in, your lights can come on earlier. In the morning, turn them off once it’s bright enough outside.

Satellite Illuminance gives Home Assistant an **Outdoor illuminance** sensor. Illuminance means how much light reaches a surface. It’s measured in **lux**, and a higher number means brighter conditions. The integration estimates how much light reaches level ground at your home. It starts with the Sun’s position and uses frequently updated NOAA satellite imagery to adjust for clouds in your area.

## Where does it work?

The sensor can estimate clear-sky light levels anywhere. Cloud adjustments are available wherever NOAA’s GOES-East or GOES-West satellites provide usable cloud data. Their wider views reach beyond the contiguous U.S. to places like Hawaii, southern Canada, Mexico, the Caribbean, and much of Central and South America. Cloud data can be less reliable near the edge of the satellites’ view. Outside usable coverage, the sensor uses the clear-sky estimate. [NOAA GOES coverage maps](https://goes.noaa.gov/)

## Give your lights a better bedtime

Watch the sensor around dawn, dusk, or on a particularly gloomy afternoon. Note the lux reading when you’d normally reach for the light switch. Use that as a starting point for a Home Assistant **Numeric state** trigger on **Outdoor illuminance**.

- **Turn lights on** when the reading drops below your chosen level and stays there for a few minutes.
- **Turn lights off** when it rises above a slightly higher level and stays there for a few minutes. That gap helps keep the lights from flipping back and forth when the sky can’t make up its mind.

<!-- ha-marketplace:exclude-start -->
## Installation

Requires Home Assistant 2025.11.0 or later.

[![Open Satellite Illuminance in Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jamesmikesell&repository=ha-satellite-illuminance&category=integration)

On Home Assistant 2026.11 and later, the link opens Marketplace. You can also go to **Settings → Marketplace → Add from link**, enter this repository’s URL, and select **Install**.

On Home Assistant 2025.11 through 2026.10, the link opens HACS if you have it installed. You can also add this repository’s URL in **HACS → Custom repositories** as an **Integration**, then download Satellite Illuminance. Restart Home Assistant after installation.

For manual installation, copy the `custom_components/satellite_illuminance` directory from a release into your Home Assistant configuration’s `custom_components` directory and restart Home Assistant.

<!-- ha-marketplace:exclude-end -->

## Set it up

After installation, go to **Settings → Devices & services → Add integration → Satellite Illuminance**. It uses the latitude, longitude, and elevation already set in Home Assistant.

Start with the defaults and use the integration’s **Configure** menu to make changes. Saving changes reloads the integration. The averaging window fills as scans come in.

| Setting | Default and range | What it does and when to change it |
| --- | --- | --- |
| **Cloud sampling radius** | 10 km (2–50 km) | How far around your home to look for clouds. Try a smaller radius if clouds farther away are affecting your reading too much. Try a larger one if you want a steadier reading across a wider area. |
| **Cloud averaging window** | 15 minutes (0–120 minutes) | How much recent cloud history goes into the standard estimate. Shorten it to follow changes sooner, or lengthen it to smooth out passing clouds. Set it to **0** to use the latest scan as soon as it arrives. |
| **Startup satellite grace period** | 30 minutes (0–120 minutes) | How long the sensor can show **Unknown** after startup while it waits for usable cloud data. Keep the wait if you’d prefer to give satellite data time to arrive before your automations see a reading. Shorten it if you want a number sooner. Set it to **0** to get a clear-sky estimate right away if a scan is missing. At night and outside satellite coverage, the sensor publishes right away. |

## What to expect from the satellite data

The lux estimate updates about **once a minute** as the Sun moves. The integration checks NOAA’s GOES-East and GOES-West feeds **every five minutes** while the Sun is up or less than 6° below the horizon. New images typically come every five minutes over the contiguous United States and every ten minutes in the wider view, plus time to process and deliver them. A fast-moving cloud can get to your house before its picture does.

If a usable scan is missing or too old, the sensor can fall back to its clear-sky estimate. The standard cloud adjustment usually expires after 30 minutes. At dusk, the integration can carry a recent correction forward and fade it out after sunset. Recent scans can also be reused after a restart when the location and sampling radius match and the scans are still fresh.

Trees, hills, buildings, local haze, moonlight, and streetlights can all make the light at your doorstep differ from the estimate.

Home Assistant downloads the relevant parts of the scans over HTTPS and checks your location against them locally. No account or API key is needed. [NOAA’s public GOES archive](https://registry.opendata.aws/noaa-goes/)

## How clouds change the estimate

During the day, the integration uses satellite data to estimate where clouds are and how much light they let through. Near dawn and dusk, when cloud thickness is harder to measure, infrared imagery helps the integration estimate how much of the area is cloudy.

When the Sun is just above the horizon, the integration can also blend in an estimate tuned using ground measurements if it has a usable cloud scan for the contiguous United States. This part of the calculation blends in new scans over 15 minutes. The **Cloud averaging window** setting controls the standard calculation. [Research methods and validation](research/twilight/README.md)

## Check what the sensor is seeing

If a reading surprises you, compare it with `clear_sky_lux`, the estimate before adjusting for clouds. The `cloud_data_status` attribute tells you what the standard calculation is using. For example, `satellite` means it has daytime cloud data, `infrared_cloud_mask` means it is using an infrared cloud map, and `stale` means the last usable daytime scan aged out.

Enable **Daytime cloud cover** and **Infrared cloud cover** from the integration’s entity list if you want to graph how cloudy the area looks in each kind of scan. Both are disabled by default and show **Unknown** when there’s no fresh data for that sensor or the Sun is at least 6° below the horizon.

<details>
<summary>Sensor attribute reference</summary>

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

</details>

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
