"""Reference experiment equivalence and trust boundaries for the real bundle."""
import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from shapely.geometry import shape

from application.backprop import build_estimates
from domain.backprop import BackpropModel
from infrastructure.real_dataset import BUNDLE, load_bundle


@pytest.fixture
def bundle():
    return load_bundle()


def test_matches_all_original_temporal_predictions(bundle):
    _, artifact, _ = bundle
    model = BackpropModel(artifact)
    reference = json.loads((Path(__file__).parent / "fixtures/backprop_temporal.json").read_text())
    assert len(reference) == 35
    for row in reference:
        actual = model.predict(row["bands"])
        assert actual.value == pytest.approx(row["value"], abs=1e-10)
        assert actual.dispersion == pytest.approx(row["dispersion"], abs=1e-10)


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), True, "0.02", 2000])
def test_rejects_nonfinite_or_unscaled_bands(bundle, invalid):
    catalog, artifact, _ = bundle
    bands = {**catalog["samples"][0]["bands"], "B02_mediana": invalid}
    with pytest.raises(ValueError):
        BackpropModel(artifact).predict(bands)


def test_rejects_wrong_scaler_dimensions_and_architecture(bundle):
    _, artifact, _ = bundle
    for field, value in [("x_scale", [0] * 5), ("x_mean", [1]), ("members", []), ("activation", "relu")]:
        with pytest.raises(ValueError):
            BackpropModel({**artifact, field: value})
    invalid = copy.deepcopy(artifact)
    invalid["members"][0]["weights"][1] = [[1, 2]]
    with pytest.raises(ValueError):
        BackpropModel(invalid)


def test_fourteen_real_shorelines_and_original_station_coordinates(bundle):
    catalog, _, _ = bundle
    assert catalog["provenance"]["missing_shorelines"] == []
    for lake in catalog["lakes"]:
        geometry = shape(lake["geom"])
        assert geometry.geom_type in {"Polygon", "MultiPolygon"}
        assert geometry.is_valid and not geometry.is_empty
        assert lake["shoreline_source"]["metadata_url"].startswith("https://")
    tinquilco = next(l for l in catalog["lakes"] if l["dataset_name"] == "Tinquilco")
    assert tinquilco["shoreline_source"]["source_id"] == "relation/18458964"
    station = next(s for s in catalog["stations"] if s["code"] == "09416005-7")
    assert station["point"]["coordinates"] == [-71.72027778, -39.15861111]
    assert station["shoreline_check"]["inside_or_boundary"] is False
    assert "Fuera del contorno" in station["description"]


def test_bundle_rejects_modified_weights_and_empty_contour(tmp_path):
    for filename in ["catalog.json", "model.json"]:
        (tmp_path / filename).write_bytes((BUNDLE / filename).read_bytes())
    (tmp_path / "model.json").write_bytes((tmp_path / "model.json").read_bytes() + b" ")
    with pytest.raises(ValueError, match="procedencia"):
        load_bundle(tmp_path)
    (tmp_path / "model.json").write_bytes((BUNDLE / "model.json").read_bytes())
    catalog = json.loads((tmp_path / "catalog.json").read_text(encoding="utf-8"))
    catalog["lakes"][0]["geom"] = {"type": "GeometryCollection", "geometries": []}
    (tmp_path / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    with pytest.raises(ValueError, match="Geometría"):
        load_bundle(tmp_path)


def test_traceable_estimates_preserve_sampling_date_and_quality_warnings(bundle):
    catalog, artifact, _ = bundle
    lakes = {l["dataset_name"]: l["id"] for l in catalog["lakes"]}
    stations = {s["code"]: s["id"] for s in catalog["stations"]}
    rows = build_estimates(artifact, catalog["samples"], lakes, stations)
    assert len(rows) == 162
    for source, row in zip(catalog["samples"], rows):
        assert row["prediction"]["status"] == "experimental"
        assert row["prediction"]["station_id"] == stations[source["estacion_id"]]
        assert row["measurement"]["measured_at"] == source["sample_date"]
        assert row["measurement"]["time_precision"] == "date"
        if source["lago"] == "Budi":
            assert any("Budi no estuvo" in warning for warning in row["prediction"]["warnings"])
    with pytest.raises(ValueError, match="duplicada"):
        build_estimates(artifact, catalog["samples"][:1] * 2, lakes, stations)


def test_estimates_require_authentication_before_database_access():
    from app.main import app
    with TestClient(app) as http:
        response = http.get("/api/v1/lakes/027651fa-7c5b-4aa3-9d00-b151a9fb6f6b/estimates")
    assert response.status_code == 401
