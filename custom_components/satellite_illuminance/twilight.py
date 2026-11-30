"""Evaluate a fitted twilight candidate using only the standard library."""

import json
from math import expm1, isfinite, log1p
from pathlib import Path


def transform(column: str, value: float) -> float:
    """Compress irradiance, height and depth while retaining mask fractions."""
    return value if column == "cloud_fraction" else log1p(max(value, 0))


def predict_ghi(model: dict, clear_ghi: float, dusk: bool, products: dict) -> float:
    """Evaluate portable coefficients in watts per square meter."""
    features = [transform("clear", clear_ghi), float(dusk)]
    for column in model["input_order"][2::2]:
        median = model["transformed_medians"][column]
        value = products.get(column)
        present = value is not None and isfinite(value)
        features.extend(
            (transform(column, value) if present else median, float(not present))
        )
    log_ghi = model["intercept"] + sum(
        coefficient * value
        for coefficient, value in zip(model["coefficients"], features, strict=True)
    )
    return max(0.0, expm1(log_ghi))


def predict_lux(
    model: dict, clear_ghi: float, solar_elevation: float, dusk: bool, products: dict
) -> float:
    """Convert the in-domain irradiance prediction using the assumed efficacy."""
    lower, upper = model["domain_elevation_deg"]
    if not lower <= solar_elevation < upper:
        raise ValueError("Solar elevation is outside the fitted twilight range")
    return model["efficacy_lm_per_w"] * predict_ghi(model, clear_ghi, dusk, products)


def blend_weight(elevation: float) -> float:
    """Crossfade into and out of the tested 0–15° low-sun band."""
    return max(0.0, min(1.0, elevation / 2, (15 - elevation) / 2))


def load_model() -> dict:
    """Read the model bundled with the integration."""
    return json.loads(Path(__file__).with_name("twilight-model.json").read_text())
