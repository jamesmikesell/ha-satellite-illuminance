# Twilight irradiance and GOES cloud study

This experiment compares NOAA satellite products against measured global horizontal irradiance (GHI) near dawn and dusk. It fits and exports a small model suitable for testing alongside Satellite Illuminance. It uses NOAA National Centers for Environmental Information (NCEI) ground observations and NOAA NESDIS GOES products. The project does not call the NWS forecast API.

## Reproduce the study

Run from the repository root with Python 3.14. The research dependencies are separate from the Home Assistant integration.

```bash
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -r research/twilight/requirements.txt

python -m research.twilight all \
  --start 2026-11-24 --end 2026-11-29 \
  --cadence 15 --radius 10 --workers 12 \
  --output replay-output/twilight-study
```

Dates are inclusive and use each station’s local standard time. The ground observations themselves are five-minute averages. At the 15-minute cadence the tool takes every third average, which reduces downloads. Set `--cadence 5` to use every available average. The six-day run below retrieved 1,422 satellite scene files and took several minutes. The process downloads each selected compressed scene once, samples every station assigned to it, and saves extracted features in `scene-cache/` for reuse. Files in `replay-output/` are local research artifacts.

The stages can also run independently with the same output folder.

| Stage | Module | Purpose and output |
| --- | --- | --- |
| `ground` | `ground.py` | Find eligible NOAA USCRN sites and extract quality-controlled GHI, timestamp, solar elevation, elevation above sea level, and dawn/dusk direction. Writes `ground.csv`. |
| `satellite` | `satellite.py` | Match NOAA GOES-East and GOES-West CONUS scenes to the ground rows. Writes `matched.csv`, including source filenames, scene age, extracted values and quality fractions, and `satellite-errors.json`. Empty feature cells are missing retrievals. |
| `analyze` | `model.py` | Train and score comparable models on held-out sites and days. Writes `scores.csv`, `paired-comparisons.csv`, `coverage.csv`, `heldout-predictions.csv`, `validation.png`, and `candidate-model.json`. |
| Inference | `predict.py` | Evaluate the exported model using the Python standard library. `predict_ghi` returns W/m². `predict_lux` applies the configured lumens-per-watt value and checks the fitted solar elevation range. |

## Data and validation

- Ground truth is USCRN five-minute GHI with the solar radiation quality flag clear. Solar position is geometric, evaluated at the midpoint of the five-minute interval. The study includes both directions of travel from −6° up to 15°. Altitudes are converted from feet to meters. [USCRN data and documentation](https://www.ncei.noaa.gov/access/crn/products.html) · [USCRN time and quality definitions](https://www.ncei.noaa.gov/pub/data/uscrn/products/subhourly01/README.txt) · [Diamond et al., 2013](https://doi.org/10.1175/BAMS-D-12-00170.1)
- For each station, choose the preferred covering GOES CONUS view and the latest scan whose file creation time precedes the midpoint and whose observation is within 20 minutes. Ground clock alignment uses NOAA filenames as an earliest-availability proxy. Each feature uses a 10 km radius by default. [NOAA GOES archive](https://registry.opendata.aws/noaa-goes/) · [NOAA ABI product catalog](https://www.ncei.noaa.gov/products/goes-terrestrial-weather-abi-glm)
- ACMC provides quality-filtered cloudy pixel fraction. CODC provides separate median daytime (DCOMP) and nighttime (NCOMP) optical depths, identified by product flags. The minimally screened COD already excludes fill, snow/ice and glint. The stricter variants also reject nonconvergence and depths outside 0.5–50 for daytime and 1–8 for nighttime. ACHAC provides median good-quality cloud-top height where reported. The standalone products use their native grids. The statistical models can use the availability of individual features, so a skill difference need not come solely from the numerical retrieval. [GOES COD quality limits](https://www.ncei.noaa.gov/access/metadata/landing-page/bin/iso?id=gov.noaa.ncdc%3AC01508) · [NOAA GOES-18 product validation ranges](https://www.noaasis.noaa.gov/pdf/ps-pvr/goes18/ABI/Cloud%20Optical%20Depth/Full/GOES-18_ABI_L2_CloudOpticalProperties_Full_ReadMe.pdf)
- Fit ridge regression to `log(1 + GHI)` from the existing integration’s solar baseline, dawn/dusk direction, and selected cloud fields. Missing predictors use training-fold medians plus missing-value indicators. Comparisons use the same test rows. The paired CSV also reports each product on the subset where it was available. Model selection uses mean absolute log error to give low light more influence than an error measured only in W/m². The primary split holds out **both** a group of 1° site cells and an entire local date. Separate location-only and date-only scores are available.
- The fit runs in W/m². The CSV’s `reference_proxy_lux` is measured GHI multiplied by **120 lm/W**. Model lux uses the same conversion. This is an estimate of visible illuminance. Neither the ground instrument’s spectral response nor the effective conversion was calibrated for these twilight observations. Changing the efficacy simply rescales lux. [Measured USCRN radiation](https://www.ncei.noaa.gov/access/crn/elements.html) · [Perez et al. on variable luminous efficacy](https://www.cuepe.ch/html/biblio/pdf/perez-ineichen%201990%20-%20modelling%20daylight%20%28se%29.pdf)

## Initial findings

November 24–29, 2026 yielded **11,990 records at 114 stations** and **1,422 matched GOES scenes**, with no failed satellite listings or scene reads. Lower held-out log error is better.

| Solar elevation | Ground records | Solar-only fitted | Mask | Nighttime COD | Daytime COD | Cloud-top height | All raw products |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| −6° to −3° | 1,524 | 0.020 | 0.026 | 0.038 | 0.020 | 0.026 | 0.034 |
| −3° to 0° | 1,592 | 0.322 | 0.383 | 0.388 | 0.324 | 0.375 | 0.385 |
| 0° to 8° | 4,444 | 1.380 | 1.298 | 1.257 | 1.340 | 1.312 | **1.229** |
| 8° to 15° | 4,430 | 1.174 | 1.066 | 1.124 | 0.797 | 1.089 | **0.767** |

- **Below the horizon:** No cloud product improved on the solar-only fit across all held-out rows in either band. Around 98% of those observations reported zero GHI. On the subset with screened nighttime COD available from −3° to 0°, it reduced irradiance MAE from 0.593 to 0.393 W/m². That result is conditional on availability and smaller than the ground product’s 1 W/m² reporting increment. The dataset does not establish which source estimates true below-horizon lux best.
- **0° to 8°:** Nighttime COD was the strongest individual cloud product by held-out log error, with about 71% coverage. The cloud mask had complete coverage and lower low-sun W/m² MAE than nighttime COD alone. The combination of products performed better on both metrics than either individually.
- **8° to 15°:** Daytime COD was the strongest individual cloud product, with about 90% coverage. The strict daytime COD filter yielded no usable values across the study. Minimally screened daytime COD still carried predictive information after fitting. This supports testing it as a learned predictor with quality and availability considered. It does not vindicate interpreting heavily flagged COD literally as a visible transmission coefficient.
- **Overall:** The combined candidate reduced mean absolute log error from **0.991 to 0.794** and irradiance MAE from **30.0 to 19.9 W/m²** compared with the fitted solar-only baseline. A mask-plus-daytime-COD model used fewer products for a similar W/m² error of **19.8** and a slightly higher log error of **0.824**. Cloud-top height on its own was less useful than the mask in this study.

## Evaluate the fitted candidate

The checked-in [candidate coefficients](candidate-model.json) come from the run above. The JSON identifies the feature order, transformations through the predictor, missing-data medians, study dates, and SHA-256 of the matching CSV. A shadow comparison can call it in-process without fitting dependencies.

```python
import json
from pathlib import Path

from research.twilight.predict import predict_lux

model = json.loads(Path("research/twilight/candidate-model.json").read_text())
lux = predict_lux(
    model,
    clear_ghi=55.0,
    solar_elevation=5.0,
    dusk=False,
    products={
        "cloud_fraction": 0.9,
        "cod_night_raw": 3.0,
        "cloud_height_km": 2.0,
    },
)
```

Use the production `clear_sky_lux(...) / 120` as `clear_ghi` and supply cloud features with the same definitions and spatial radius as this study. The integration blends this model in from 0° to 15° and retains its standard calculation outside that band. This experiment covers six consecutive late-November days, uses a fixed 15-minute sampling cadence and near-fresh CONUS scenes, and has no independent lux readings. Separate-season tests, tests across scan ages, and co-located lux measurements would be needed before replacing live calculations, especially below the horizon.

## Compare the model with the live calculator

First generate a baseline using `scripts.replay_illuminance` from the repository root. Then run the fitted model in shadow mode with the same coordinates and radius.

```bash
python -m research.twilight.shadow \
  --replay replay-output/morning.csv \
  --latitude 40.7 --longitude -80.1 --radius 10 \
  --mark 08:30 --output replay-output/morning-shadow
```

This matches GOES cloud features to the replay’s five-minute polling grid. It writes `comparison.png` and `comparison.csv`, along with the matched satellite inputs and any errors. The plot shows the baseline calculator, the fitted model’s raw response, and the original five-minute blending experiment. The experimental comparison crossfades to the baseline calculator over 0°–2° and 13°–15°. Outside 0°–15° it uses the baseline calculator. Add `--fitted` to `scripts.replay_illuminance` to replay the production implementation with its 15-minute blend.
