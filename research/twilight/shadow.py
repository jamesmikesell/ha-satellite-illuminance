"""Compare the fitted twilight model with an existing integration replay."""

import argparse
import json
from datetime import time, timedelta
from pathlib import Path

import matplotlib.dates as mdates
import pandas as pd
from matplotlib import pyplot as plt

from custom_components.satellite_illuminance.goes import sectors
from custom_components.satellite_illuminance.twilight import blend_weight

from .predict import predict_lux
from .satellite import collect_satellite

POLL_MINUTES = 5
FEATURES = ("cloud_fraction", "cod_day_raw", "cod_night_raw", "cloud_height_km")


def evaluate(args):
    replay = pd.read_csv(args.replay)
    replay["time"] = pd.to_datetime(replay["time"])
    replay["poll"] = replay["time"].dt.floor("5min")
    angles = replay["solar_elevation_deg"]
    in_range = angles.ge(0) & angles.lt(15)
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    polls = replay.loc[in_range, ["poll"]].drop_duplicates()
    if polls.empty:
        raise SystemExit("The replay has no samples between 0° and 15°.")
    source = next(
        (item for item in sectors(args.latitude, args.longitude) if item.name == "C"),
        None,
    )
    if source is None:
        raise SystemExit("The fitted model comparison needs GOES CONUS coverage.")
    polls = (
        pd.concat(
            [polls, polls.assign(poll=polls["poll"] - timedelta(minutes=POLL_MINUTES))],
            ignore_index=True,
        )
        .drop_duplicates()
        .sort_values("poll")
    )
    pd.DataFrame(
        {
            "time_utc": polls["poll"]
            .dt.tz_convert("UTC")
            .map(lambda value: value.isoformat()),
            "station": f"shadow_{args.latitude:g}_{args.longitude:g}",
            "latitude": args.latitude,
            "longitude": args.longitude,
            "satellite": source.satellite,
        }
    ).to_csv(output / "shadow-polls.csv", index=False)
    collect_satellite(
        output / "shadow-polls.csv", output / "shadow-matched.csv", args.radius, 12
    )
    samples = pd.read_csv(output / "shadow-matched.csv")
    features = {
        pd.Timestamp(row["time_utc"]): row for row in samples.to_dict("records")
    }
    model = json.loads(args.model.read_text())
    replay["fitted_lux"] = float("nan")
    replay["shadow_lux"] = replay["estimated_lux"].astype(float)
    replay["fitted_weight"] = 0.0
    for index, row in replay.loc[in_range].iterrows():
        angle = row["solar_elevation_deg"]
        clear_ghi = row["clear_sky_lux"] / model["efficacy_lm_per_w"]
        latest = features[row["poll"]]
        previous = features[row["poll"] - timedelta(minutes=POLL_MINUTES)]
        if not any(pd.notna(latest.get(field)) for field in FEATURES):
            continue
        dusk = index > 0 and angle < angles.iloc[index - 1]
        latest_lux = predict_lux(model, clear_ghi, angle, dusk, latest)
        previous_lux = (
            predict_lux(model, clear_ghi, angle, dusk, previous)
            if any(pd.notna(previous.get(field)) for field in FEATURES)
            else row["estimated_lux"]
        )
        fraction = (row["time"] - row["poll"]).total_seconds() / (60 * POLL_MINUTES)
        fitted = previous_lux + fraction * (latest_lux - previous_lux)
        weight = blend_weight(angle)
        replay.loc[index, ["fitted_lux", "shadow_lux", "fitted_weight"]] = (
            latest_lux,
            row["estimated_lux"] * (1 - weight) + fitted * weight,
            weight,
        )
    replay.to_csv(output / "comparison.csv", index=False)
    graph(replay, args.mark, output / "comparison.png")


def graph(replay, mark, path):
    plt.switch_backend("Agg")
    times = replay["time"]
    tz = times.dt.tz
    marker = pd.Timestamp.combine(times.iloc[0].date(), mark).tz_localize(tz)
    fig, (main, detail, weights) = plt.subplots(
        3, 1, figsize=(11, 8.5), height_ratios=(2.5, 2.2, 1), layout="constrained"
    )
    main.plot(
        times, replay["clear_sky_lux"], "--", c="#8c795e", label="Clear-sky baseline"
    )
    for ax, rows in (
        (main, replay),
        (
            detail,
            replay.loc[
                times.between(
                    marker - timedelta(minutes=25), marker + timedelta(minutes=30)
                )
            ],
        ),
    ):
        ax.plot(
            rows["time"],
            rows["estimated_lux"],
            c="#a54830",
            lw=2,
            label="Current integration",
        )
        ax.plot(
            rows["time"],
            rows["shadow_lux"],
            c="#176489",
            lw=2,
            label="Fitted model with gradual blending",
        )
        if ax is detail:
            ax.plot(
                rows["time"],
                rows["fitted_lux"],
                c="#176489",
                lw=1,
                ls="--",
                alpha=0.7,
                label="Fitted model before blending",
            )
        ax.set_ylabel("Illuminance (lx)")
        ax.set_ylim(bottom=0)
        ax.legend(loc="upper left", frameon=False)
    main.set_title(f"Satellite Illuminance comparison · {times.iloc[0]:%B %d, %Y}")
    detail.set_title("Morning handoff detail")
    weights.plot(
        times,
        replay["daytime_cod_weight"],
        c="#a54830",
        label="Current daytime COD weight",
    )
    weights.plot(
        times, replay["fitted_weight"], c="#176489", label="Fitted model weight"
    )
    weights.set(ylabel="Weight", ylim=(-0.05, 1.1), xlabel="Local time")
    weights.legend(loc="upper left", frameon=False, ncols=2)
    for ax in (main, detail, weights):
        ax.axvline(marker, ls=":", c="#514c48")
        ax.grid(alpha=0.2)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=tz))
    fig.savefig(path, dpi=170)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replay", type=Path, required=True, help="CSV from scripts.replay_illuminance"
    )
    parser.add_argument(
        "--model", type=Path, default=Path(__file__).with_name("candidate-model.json")
    )
    parser.add_argument("--latitude", type=float, required=True)
    parser.add_argument("--longitude", type=float, required=True)
    parser.add_argument("--radius", type=float, default=10)
    parser.add_argument("--mark", type=time.fromisoformat, default=time(8, 30))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not (
        2 <= args.radius <= 50
        and -90 <= args.latitude <= 90
        and -180 <= args.longitude <= 180
    ):
        parser.error("Provide valid coordinates and a radius between 2 and 50 km.")
    evaluate(args)


if __name__ == "__main__":
    main()
