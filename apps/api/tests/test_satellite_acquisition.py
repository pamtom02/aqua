"""Quality, acquisition provenance, provider boundaries and authenticated routes."""

import io
import json
import tarfile
from datetime import date, datetime, timezone
from uuid import uuid4

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from application.acquire_satellite import process_acquisition
from domain.backprop import BackpropModel
from domain.satellite_acquisition import (
    AcquisitionError,
    Scene,
    screen_pixels,
    validate_period,
)
from infrastructure.copernicus import (
    BASE,
    TOKEN_URL,
    CopernicusProvider,
    grid,
    unpack_response,
)
from infrastructure.real_dataset import load_bundle

SCENE_ID = "S2B_MSIL2A_20261120T143739_N0511_R053_T18HYG_20261120T180001"
SCENE = Scene(SCENE_ID, datetime(2026, 11, 20, 14, 37, 39, tzinfo=timezone.utc), 5)
STATION = {
    "id": str(uuid4()),
    "lake_id": str(uuid4()),
    "code": "DGA-1",
    "point": {"type": "Point", "coordinates": [-72.3, -39.7]},
}


def raster():
    pixels = np.full((12, 41, 41), 0.02, dtype="float32")
    pixels[10], pixels[11] = 6, 1
    return pixels


def raster_bytes(station=STATION):
    _, _, bounds = grid(*station["point"]["coordinates"])
    with MemoryFile() as memory:
        with memory.open(
            driver="GTiff",
            width=41,
            height=41,
            count=12,
            dtype="float32",
            crs="EPSG:32718",
            transform=from_origin(bounds[0], bounds[3], 20, 20),
        ) as dataset:
            dataset.write(raster())
        return memory.read()


def response_archive(*, product=SCENE_ID, tif=None):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, data in [
            ("default.tif", tif if tif is not None else raster_bytes()),
            ("userdata.json", json.dumps({"tiles": [{"productId": product}]}).encode()),
        ]:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return output.getvalue()


@pytest.mark.parametrize(
    "start,end",
    [
        (date(2016, 1, 1), date(2016, 1, 2)),
        (date(2026, 11, 1), date(2026, 12, 1)),
        (date(2026, 11, 21), date(2026, 11, 20)),
        (date(2026, 1, 1), date(2026, 3, 1)),
    ],
)
def test_period_limits(start, end):
    with pytest.raises(ValueError):
        validate_period(start, end, date(2026, 11, 29))


def test_water_mask_medians_and_cloud_buffer_match_reference():
    pixels = raster()
    transform = from_origin(-410, 410, 20, 20)
    bands, quality = screen_pixels(pixels, 0, 0, transform)
    assert quality["accepted"] and quality["valid_pixels"] == quality["total_pixels"]
    assert bands["B02_mediana"] == pytest.approx(0.02)
    pixels[10, 20, 20] = 9
    _, rejected = screen_pixels(pixels, 0, 0, transform)
    assert not rejected["accepted"]
    assert "center_not_water" in rejected["reasons"]
    assert rejected["valid_fraction"] < 0.8


def test_reference_distance_transform_equivalence_and_negatives():
    # Independently compute each sample pixel's distance to every excluded cell.
    pixels = raster()
    pixels[0] = -0.002
    pixels[10, 17, 17] = 3
    pixels[11, 15, 22] = 0
    _, quality = screen_pixels(pixels, 0, 0, from_origin(-410, 410, 20, 20))
    invalid = np.argwhere((pixels[10] != 6) | (pixels[11] != 1))
    expected = 0
    for row in range(41):
        for col in range(41):
            if (row - 20) ** 2 + (col - 20) ** 2 <= 9:
                if all((row - r) ** 2 + (col - c) ** 2 >= 9 for r, c in invalid):
                    expected += 1
    assert quality["valid_pixels"] == expected
    assert quality["negative_reflectance_count"] == expected


def test_nodata_and_unstable_spectral_denominators_never_estimate():
    for value in [float("nan"), 0.0]:
        pixels = raster()
        pixels[:10] = value
        _, quality = screen_pixels(pixels, 0, 0, from_origin(-410, 410, 20, 20))
        assert not quality["accepted"]


def test_even_pixel_medians_preserve_float64_training_precision():
    pixels = raster()
    gx, gy = np.meshgrid(np.arange(41), np.arange(41))
    radius = np.hypot(gx * 20 - 400 - 10, 400 - gy * 20 - 10) <= 60
    count = int(radius.sum())
    assert count % 2 == 0
    low, high = np.float32(0.12345678), np.float32(0.12345679)
    values = np.full(count, low, dtype="float32")
    values[count // 2 :] = high
    pixels[0, radius] = values
    bands, quality = screen_pixels(pixels, 10, 10, from_origin(-410, 410, 20, 20))
    assert quality["accepted"]
    assert bands["B02_mediana"] == (float(low) + float(high)) / 2


def provider_with(handler):
    return CopernicusProvider(
        "test-client", "test-provider-secret", transport=httpx.MockTransport(handler)
    )


def test_catalog_download_scene_check_and_cached_token():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if str(request.url) == TOKEN_URL:
            assert request.headers.get("authorization") is None
            return httpx.Response(
                200, json={"access_token": "test-token-" * 3, "expires_in": 300}
            )
        assert request.headers["authorization"].startswith("Bearer ")
        if request.url.path.endswith("search"):
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "id": SCENE_ID,
                            "properties": {
                                "datetime": SCENE.acquired_at.isoformat(),
                                "eo:cloud_cover": 5,
                            },
                            "geometry": {
                                "type": "Polygon",
                                "coordinates": [
                                    [
                                        [-73, -40],
                                        [-72, -40],
                                        [-72, -39],
                                        [-73, -39],
                                        [-73, -40],
                                    ]
                                ],
                            },
                        }
                    ]
                },
            )
        body = json.loads(request.content)
        assert request.headers["accept"] == "application/tar"
        assert body["input"]["data"][0]["processing"]["harmonizeValues"] is False
        assert 'mosaicking:"TILE"' in body["evalscript"]
        return httpx.Response(
            200, content=response_archive(), headers={"content-type": "application/tar"}
        )

    provider = provider_with(handler)
    scenes = provider.search(STATION, date(2026, 11, 19), date(2026, 11, 21))
    actual = provider.acquire(STATION, scenes[0])
    assert actual["quality"]["accepted"]
    assert len(actual["raster_sha256"]) == 64
    assert actual["provenance"]["scene_id"] == SCENE_ID
    assert seen.count(TOKEN_URL) == 1
    assert "test-provider-secret" not in json.dumps(actual["provenance"])
    provider.close()


def test_raster_without_scene_metadata_cannot_produce_an_estimate():
    def handler(request):
        if str(request.url) == TOKEN_URL:
            return httpx.Response(
                200, json={"access_token": "test-token-" * 3, "expires_in": 300}
            )
        return httpx.Response(
            200, content=raster_bytes(), headers={"content-type": "image/tiff"}
        )

    provider = provider_with(handler)
    try:
        with pytest.raises(AcquisitionError, match="invalid_provider_response"):
            provider.acquire(STATION, SCENE)
    finally:
        provider.close()


@pytest.mark.parametrize("status", [302, 401, 403, 429, 503])
def test_provider_errors_never_leak_body_or_follow_redirects(status):
    def handler(request):
        return httpx.Response(
            status,
            text="secret-provider-diagnostic",
            headers={"Location": "http://127.0.0.1"},
        )

    provider = provider_with(handler)
    with pytest.raises(AcquisitionError) as error:
        provider.search(STATION, date(2026, 11, 19), date(2026, 11, 21))
    assert "secret" not in str(error.value)
    assert error.value.retryable is (status in {429, 503})
    provider.close()


@pytest.mark.parametrize(
    "size,headers", [(2 * 1024 * 1024 + 1, {}), (10, {"content-encoding": "gzip"})]
)
def test_provider_response_limits(size, headers):
    provider = provider_with(
        lambda request: httpx.Response(200, content=b"x" * size, headers=headers)
    )
    with pytest.raises(AcquisitionError):
        provider._request(
            BASE + "/catalog/v1/search", authenticated=False, json_body={}
        )
    provider.close()


def test_mismatched_scene_and_hostile_tar_rejected():
    def handler(request):
        if str(request.url) == TOKEN_URL:
            return httpx.Response(
                200, json={"access_token": "test-token-" * 3, "expires_in": 300}
            )
        return httpx.Response(200, content=response_archive(product="wrong-product"))

    provider = provider_with(handler)
    with pytest.raises(AcquisitionError, match="scene_mismatch"):
        provider.acquire(STATION, SCENE)
    provider.close()
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        member = tarfile.TarInfo("../../outside")
        member.type = tarfile.SYMTYPE
        member.linkname = "/etc/passwd"
        archive.addfile(member)
    with pytest.raises(AcquisitionError):
        unpack_response(output.getvalue(), "application/tar")


def test_catalog_bounds_pagination_and_non_tiff_content():
    def handler(request):
        if str(request.url) == TOKEN_URL:
            return httpx.Response(
                200, json={"access_token": "test-token-" * 3, "expires_in": 300}
            )
        if request.url.path.endswith("search"):
            return httpx.Response(
                200, json={"features": [], "context": {"next": "repeated-cursor"}}
            )
        return httpx.Response(200, content=response_archive(tif=b"<VRTDataset/>"))

    provider = provider_with(handler)
    with pytest.raises(AcquisitionError, match="invalid_catalog"):
        provider.search(STATION, date(2026, 11, 19), date(2026, 11, 21))
    with pytest.raises(AcquisitionError, match="invalid_raster"):
        provider.acquire(STATION, SCENE)
    provider.close()


def test_application_never_invents_field_measurements_and_skips_duplicates():
    class Repository:
        def __init__(self):
            self.results = []

        def heartbeat(self):
            pass

        def stations(self, lake_id):
            return [STATION]

        def exists(self, station_id, scene_id):
            return bool(self.results)

        def finish(self, job, results, summary):
            self.results.extend(results)

    class Provider:
        def search(self, station, start, end):
            return [SCENE]

        def acquire(self, station, scene):
            return {
                "bands": {
                    f"{b}_mediana": 0.02 for b in ["B02", "B03", "B04", "B05", "B06"]
                },
                "quality": {"accepted": True},
                "raster": b"tiff",
                "raster_sha256": "a" * 64,
                "provenance": {"scene_id": scene.id},
            }

    repository = Repository()
    job = {
        "lake_id": STATION["lake_id"],
        "start_date": date(2026, 11, 19),
        "end_date": date(2026, 11, 21),
    }
    model = BackpropModel(load_bundle()[1])
    result = process_acquisition(job, repository, Provider(), model)
    assert result["estimates_created"] == 1
    saved = repository.results[0]
    assert saved["prediction"]["source"] == "satellite_acquisition"
    assert "measurement" not in saved
    assert saved["prediction"]["observed_at"] == "2026-11-20T14:37:39Z"
    assert (
        process_acquisition(job, repository, Provider(), model)["already_available"]
        == 1
    )


def test_acquisition_requires_authentication_and_write_role(monkeypatch):
    from app.main import app
    from app.auth import verify_access_token

    lake_id = str(uuid4())
    with TestClient(app) as client:
        assert client.get("/api/v1/satellite-acquisition/status").status_code == 401
        assert client.get(f"/api/v1/lakes/{lake_id}/satellite-jobs").status_code == 401
        assert (
            client.post(f"/api/v1/lakes/{lake_id}/satellite-jobs", json={}).status_code
            == 401
        )
        app.dependency_overrides[verify_access_token] = lambda: {
            "sub": str(uuid4()),
            "role": "auditor",
        }
        try:
            response = client.post(
                f"/api/v1/lakes/{lake_id}/satellite-jobs",
                json={"start_date": "2026-11-19", "end_date": "2026-11-21"},
                headers={"X-Idempotency-Key": str(uuid4())},
            )
            assert response.status_code == 403
        finally:
            app.dependency_overrides.pop(verify_access_token, None)
