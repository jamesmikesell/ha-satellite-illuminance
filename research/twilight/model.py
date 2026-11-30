"""Evaluate small irradiance models and export portable coefficients."""

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from matplotlib import pyplot as plt
from sklearn.linear_model import Ridge
from sklearn.model_selection import GroupKFold, LeaveOneGroupOut

from .predict import predict_ghi, transform

EFFICACY = 120.0
ALPHA = 10.0
PRODUCTS = {
    "mask": "cloud_fraction",
    "day_cod": "cod_day_raw",
    "day_cod_screened": "cod_day_qc",
    "night_cod": "cod_night_raw",
    "night_cod_screened": "cod_night_qc",
    "height": "cloud_height_km",
}
CANDIDATES = {
    "solar": (),
    **{name: (column,) for name, column in PRODUCTS.items()},
    "mask_day_cod": (PRODUCTS["mask"], PRODUCTS["day_cod"]),
    "mask_height": (PRODUCTS["mask"], PRODUCTS["height"]),
    "mask_screened_cod": (
        PRODUCTS["mask"],
        PRODUCTS["day_cod_screened"],
        PRODUCTS["night_cod_screened"],
    ),
    "mask_all_screened": (
        PRODUCTS["mask"],
        PRODUCTS["day_cod_screened"],
        PRODUCTS["night_cod_screened"],
        PRODUCTS["height"],
    ),
    "mask_all_raw": (
        PRODUCTS["mask"],
        PRODUCTS["day_cod"],
        PRODUCTS["night_cod"],
        PRODUCTS["height"],
    ),
}
BANDS = ("−6 to −3°", "−3 to 0°", "0 to 8°", "8 to 15°")


def _matrix(frame: pd.DataFrame, medians: dict):
    columns = [
        np.log1p(frame["clear_ghi_wm2"].to_numpy()),
        frame["twilight"].eq("dusk").to_numpy(),
    ]
    for field, median in medians.items():
        values = frame[field].to_numpy(dtype=float)
        missing = ~np.isfinite(values)
        transformed = (
            values if field == "cloud_fraction" else np.log1p(np.maximum(values, 0))
        )
        columns.extend((np.where(missing, median, transformed), missing))
    return np.column_stack(columns)


def _fit(frame: pd.DataFrame, fields: tuple):
    medians = {}
    for field in fields:
        values = frame[field].dropna()
        medians[field] = (
            transform(field, float(values.median())) if len(values) else 0.0
        )
    estimator = Ridge(alpha=ALPHA).fit(
        _matrix(frame, medians), np.log1p(frame["ghi_wm2"].to_numpy())
    )
    return {
        "intercept": float(estimator.intercept_),
        "coefficients": estimator.coef_.tolist(),
        "transformed_medians": medians,
    }


def _predict(frame: pd.DataFrame, model: dict):
    log_ghi = (
        model["intercept"]
        + _matrix(frame, model["transformed_medians"]) @ model["coefficients"]
    )
    return np.maximum(0, np.expm1(log_ghi))


def _folds(frame: pd.DataFrame):
    station = frame["site_group"].to_numpy()
    days = frame["local_date"].to_numpy()
    count = frame["site_group"].nunique()
    if count < 2 or frame["local_date"].nunique() < 2:
        raise ValueError(
            "Use at least two site groups and two dates to evaluate models"
        )
    site_splits = list(GroupKFold(n_splits=min(5, count)).split(frame, groups=station))
    day_splits = list(LeaveOneGroupOut().split(frame, groups=days))
    joint = []
    for site_train, site_test in site_splits:
        for day_train, day_test in day_splits:
            train = np.intersect1d(site_train, day_train)
            test = np.intersect1d(site_test, day_test)
            if len(train) and len(test):
                joint.append((train, test))
    return {"sites": site_splits, "days": day_splits, "sites_and_days": joint}


def _metrics(observed: np.ndarray, predicted: np.ndarray) -> dict:
    error = predicted - observed
    return {
        "n": len(observed),
        "mae_wm2": np.mean(np.abs(error)),
        "rmse_wm2": np.sqrt(np.mean(error**2)),
        "bias_wm2": np.mean(error),
        "log_mae": np.mean(np.abs(np.log1p(predicted) - np.log1p(observed))),
    }


def analyze(matched: Path, output: Path) -> None:
    frame = pd.read_csv(matched)
    frame["site_group"] = (
        np.floor(frame["latitude"]).astype(int).astype(str)
        + "/"
        + np.floor(frame["longitude"]).astype(int).astype(str)
    )
    frame["elevation_band"] = pd.cut(
        frame["elevation_deg"], [-6, -3, 0, 8, 15], labels=BANDS, right=False
    )
    subdivisions = {
        "all": np.ones(len(frame), dtype=bool),
        **{band: frame["elevation_band"].eq(band).to_numpy() for band in BANDS},
        **{value: frame["twilight"].eq(value).to_numpy() for value in ("dawn", "dusk")},
    }
    coverage = pd.DataFrame(
        {
            key: {
                label: frame.loc[mask, key].notna().mean()
                for label, mask in subdivisions.items()
            }
            for key in PRODUCTS.values()
        }
    )
    coverage["positive_ground_fraction"] = {
        label: frame.loc[mask, "ghi_wm2"].gt(0).mean()
        for label, mask in subdivisions.items()
    }
    coverage["n"] = {label: int(mask.sum()) for label, mask in subdivisions.items()}
    coverage.rename_axis("subset").to_csv(output / "coverage.csv")

    observed = frame["ghi_wm2"].to_numpy()
    metrics = []
    paired = []
    for split, folds in _folds(frame).items():
        predictions = {"clear_sky": frame["clear_ghi_wm2"].to_numpy()}
        for name, fields in CANDIDATES.items():
            values = np.full(len(frame), np.nan)
            for train, test in folds:
                fitted = _fit(frame.iloc[train], fields)
                values[test] = _predict(frame.iloc[test], fitted)
            predictions[name] = values
        for name, values in predictions.items():
            for subset, selected in subdivisions.items():
                use = selected & np.isfinite(values)
                if use.any():
                    metrics.append(
                        {
                            "validation": split,
                            "model": name,
                            "subset": subset,
                            **_metrics(observed[use], values[use]),
                        }
                    )
        if split != "sites_and_days":
            continue
        for field, source in PRODUCTS.items():
            for subset, selected in subdivisions.items():
                use = (
                    selected
                    & frame[source].notna().to_numpy()
                    & np.isfinite(predictions[field])
                )
                if use.any():
                    quality = _metrics(observed[use], predictions[field][use])
                    baseline = _metrics(observed[use], predictions["solar"][use])
                    paired.append(
                        {
                            "product": field,
                            "subset": subset,
                            "n": quality["n"],
                            "product_mae_wm2": quality["mae_wm2"],
                            "solar_mae_wm2": baseline["mae_wm2"],
                            "delta_log_mae": quality["log_mae"] - baseline["log_mae"],
                        }
                    )
        for name, values in predictions.items():
            frame[f"heldout_{name}_wm2"] = values
    scores = pd.DataFrame(metrics)
    scores.to_csv(output / "scores.csv", index=False)
    pd.DataFrame(paired).to_csv(output / "paired-comparisons.csv", index=False)
    frame["reference_proxy_lux"] = frame["ghi_wm2"] * EFFICACY
    frame.to_csv(output / "heldout-predictions.csv", index=False)
    joint = scores[
        scores["validation"].eq("sites_and_days")
        & scores["subset"].eq("all")
        & scores["model"].ne("clear_sky")
    ].sort_values("log_mae")
    winner = joint.iloc[0]["model"]
    model = {
        "candidate": winner,
        "efficacy_lm_per_w": EFFICACY,
        "target": "ground global horizontal irradiance W/m2",
        "domain_elevation_deg": [-6, 15],
        "training_days": sorted(frame["local_date"].unique()),
        "training_stations": int(frame["station"].nunique()),
        "training_records": len(frame),
        "matched_sha256": hashlib.sha256(matched.read_bytes()).hexdigest(),
        "input_order": [
            "log1p(clear_ghi_wm2)",
            "dusk",
            *(
                feature
                for field in CANDIDATES[winner]
                for feature in (field, field + "_missing")
            ),
        ],
        **_fit(frame, CANDIDATES[winner]),
    }
    (output / "candidate-model.json").write_text(json.dumps(model, indent=2) + "\n")
    # Check the exported formula agrees with the vectorized predictor.
    probe = frame.iloc[:20]
    exported = [
        predict_ghi(model, row["clear_ghi_wm2"], row["twilight"] == "dusk", row)
        for _, row in probe.iterrows()
    ]
    np.testing.assert_allclose(_predict(probe, model), exported, rtol=1e-12, atol=1e-12)

    shown = list(dict.fromkeys(["clear_sky", "solar", "mask", winner]))
    plot = scores[
        scores["validation"].eq("sites_and_days") & scores["subset"].isin(BANDS)
    ].pivot(index="subset", columns="model", values="log_mae")
    plt.switch_backend("Agg")
    fig, ax = plt.subplots(figsize=(9, 4), layout="constrained")
    plot.reindex(BANDS)[shown].plot.bar(ax=ax, rot=0)
    ax.set(
        title="Held-out twilight irradiance errors by solar elevation",
        xlabel="Geometric solar elevation",
        ylabel="Mean absolute log(1 + irradiance) error",
    )
    ax.grid(axis="y", alpha=0.2)
    fig.savefig(output / "validation.png", dpi=160)
    plt.close(fig)
    print(
        joint[["model", "n", "mae_wm2", "log_mae"]].to_string(index=False), flush=True
    )
    print(
        f"Candidate: {winner} · {len(frame)} records, {frame['station'].nunique()} stations, "
        f"{frame['local_date'].nunique()} dates",
        flush=True,
    )
