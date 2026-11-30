"""Rules for new Sentinel-2 point estimates, matching the training extraction."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from math import isfinite

import numpy as np

from domain.backprop import FEATURES, NOTICE

PROCESSING_VERSION = "cdse-water-60m-v1"
BANDS = ("B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12")
GRID_SIZE = 41
RESOLUTION = 20
RADIUS = 60


class AcquisitionError(Exception):
    """A safe, public error code; never a provider response or request."""

    def __init__(self, code, *, retryable=False):
        self.code = code
        self.retryable = retryable
        super().__init__(code)


def validate_period(start: date, end: date, today: date):
    if (
        start < date(2017, 3, 28)
        or start > end
        or end > today
        or (end - start).days > 30
    ):
        raise ValueError(
            "El período debe ser de hasta 31 días, desde 2017 y sin fechas futuras."
        )


@dataclass(frozen=True)
class Scene:
    id: str
    acquired_at: datetime
    cloud_cover: float

    def __post_init__(self):
        import re

        if not re.fullmatch(r"S2[ABC]_MSIL2A_[A-Z0-9_]{20,150}(?:\.SAFE)?", self.id):
            raise AcquisitionError("invalid_catalog")
        if (
            self.acquired_at.utcoffset() is None
            or not isfinite(self.cloud_cover)
            or not 0 <= self.cloud_cover <= 100
        ):
            raise AcquisitionError("invalid_catalog")


def screen_pixels(raster, x, y, transform):
    """Use a common 20 m grid, SCL water, 60 m interior and 60 m sample radius.

    A shift mask implements the original Euclidean-distance threshold without
    adding scipy to the server. Any non-water cell less than 60 m away excludes
    the pixel; exactly 60 m is accepted, as in the reference experiment.
    """
    if raster.shape != (12, GRID_SIZE, GRID_SIZE):
        raise AcquisitionError("invalid_raster")
    water = (raster[10] == 6) & (raster[11] == 1)
    padded = np.pad(water, 3, constant_values=False)
    interior = water.copy()
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            if dx * dx + dy * dy < 9:
                interior &= padded[
                    3 + dy : 3 + dy + GRID_SIZE, 3 + dx : 3 + dx + GRID_SIZE
                ]
    gx, gy = np.meshgrid(np.arange(GRID_SIZE), np.arange(GRID_SIZE))
    px = transform.c + (gx + 0.5) * RESOLUTION
    py = transform.f - (gy + 0.5) * RESOLUTION
    radius = np.hypot(px - x, py - y) <= RADIUS
    valid = water & interior & radius & np.isfinite(raster[:10]).all(axis=0)
    total, count = int(radius.sum()), int(valid.sum())
    fraction = count / total if total else 0.0
    reasons = []
    if not water[20, 20]:
        reasons.append("center_not_water")
    if count < 9:
        reasons.append("insufficient_pixels")
    if fraction < 0.8:
        reasons.append("insufficient_valid_fraction")
    # Preserve the spectral screening used for the original training samples.
    if count:
        values = {band: raster[i][valid].astype(float) for i, band in enumerate(BANDS)}
        denominators = (
            values["B05"] + values["B04"],
            values["B02"] + values["B03"],
            values["B03"] + values["B08"],
            values["B04"],
        )
        if any(np.any(np.abs(value) <= 1e-6) for value in denominators):
            reasons.append("unstable_index_denominator")
        if any(np.any(np.abs(value) > 2) for value in values.values()):
            reasons.append("invalid_reflectance")
    quality = {
        "accepted": not reasons,
        "reasons": reasons,
        "valid_pixels": count,
        "total_pixels": total,
        "valid_fraction": fraction,
        "radius_m": RADIUS,
        "interior_buffer_m": 60,
        "resolution_m": RESOLUTION,
        "processing_version": PROCESSING_VERSION,
        "negative_reflectance_count": int((raster[:10, valid] < 0).sum()),
    }
    bands = (
        {
            name: float(np.median(raster[i][valid].astype(float)))
            for i, name in enumerate(FEATURES)
        }
        if count
        else {}
    )
    return bands, quality


def new_estimate(
    model, station, scene, bands, quality, raster_sha256, model_id, estimate_id
):
    if not quality["accepted"]:
        raise ValueError("No se estima sobre una escena rechazada por calidad.")
    result = model.predict(bands)
    warnings = [
        NOTICE,
        "Nueva extracción satelital; sin medición de terreno contemporánea.",
        "Reflectancia BOA L2A; sin corrección atmosférica acuática específica.",
        "Dispersión entre redes, no intervalo de confianza.",
        "Coordenadas de estación: datum no declarado; WGS84 presunto.",
        "Filtros SCL de agua y costa pueden excluir floraciones intensas.",
    ]
    if result.outside_training_range:
        warnings.append("Bandas fuera del intervalo observado durante el ajuste.")
    if station.get("dataset_name") == "Budi" or station.get("lake_name") == "Lago Budi":
        warnings.append("Budi no estuvo representado en las 127 muestras de ajuste.")
    lon, lat = station["point"]["coordinates"]
    return {
        "id": estimate_id,
        "lake_id": str(station["lake_id"]),
        "station_id": str(station["id"]),
        "point_id": station["code"],
        "longitude": lon,
        "latitude": lat,
        "value": result.value,
        "unit": "µg/L",
        "variable": "chlorophyll-a",
        "observed_at": scene.acquired_at.astimezone(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z"),
        "status": "experimental",
        "scene_id": scene.id,
        "model_id": str(model_id),
        "model_version": model.version,
        "warnings": warnings,
        "source": "satellite_acquisition",
        "processing_version": PROCESSING_VERSION,
        "quality": quality,
        "raster_sha256": raster_sha256,
        "dispersion_between_networks": result.dispersion,
        "outside_training_range": result.outside_training_range,
    }
