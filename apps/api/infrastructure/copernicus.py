"""Bounded CDSE Catalog/Process adapter. Provider secrets stay in worker memory."""

import hashlib
import io
import json
import math
import tarfile
import time
from datetime import datetime, time as day_time, timedelta, timezone
from email import policy
from email.parser import BytesParser
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import rasterio
from rasterio.io import MemoryFile
from rasterio.warp import transform as project
from shapely.geometry import Point, shape

from domain.satellite_acquisition import AcquisitionError, BANDS, Scene, screen_pixels

BASE = "https://sh.dataspace.copernicus.eu"
TOKEN_URL = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
EPSG = 32718
MAX_RESPONSE = 2 * 1024 * 1024


def grid(longitude, latitude):
    xs, ys = project("EPSG:4326", f"EPSG:{EPSG}", [longitude], [latitude])
    x, y = xs[0], ys[0]
    cx, cy = math.floor(x / 20) * 20 + 10, math.floor(y / 20) * 20 + 10
    return x, y, [cx - 410, cy - 410, cx + 410, cy + 410]


def process_request(station, scene):
    longitude, latitude = station["point"]["coordinates"]
    _, _, bbox = grid(longitude, latitude)
    product = scene.id.removesuffix(".SAFE")
    bands = list(BANDS) + ["SCL", "dataMask"]
    # The script is server-owned. Product IDs have a strict domain allowlist.
    script = (
        "//VERSION=3\nconst PRODUCT="
        + json.dumps(product)
        + ";const BANDS="
        + json.dumps(bands)
        + ";\n"
        + """
function setup() {
  return {input:[{bands:BANDS}], mosaicking:"TILE",
          output:{id:"default", bands:12, sampleType:"FLOAT32"}};
}
function preProcessScenes(c) {
  c.scenes.tiles=c.scenes.tiles.filter(t =>
    (t.productId||"").replace(/\\.SAFE$/, "")===PRODUCT ||
    (t.dataPath||"").split("/").some(p=>p.replace(/\\.SAFE$/, "")===PRODUCT));
  return c;
}
function evaluatePixel(samples) {
  if (samples.length!==1) return Array(12).fill(0);
  return BANDS.map(b=>samples[0][b]);
}
function updateOutputMetadata(scenes,inputMetadata,outputMetadata) {
  outputMetadata.userData={tiles:scenes.tiles, serviceVersion:inputMetadata.serviceVersion};
}
"""
    )
    return {
        "input": {
            "bounds": {
                "bbox": bbox,
                "properties": {"crs": f"http://www.opengis.net/def/crs/EPSG/0/{EPSG}"},
            },
            "data": [
                {
                    "type": "sentinel-2-l2a",
                    "dataFilter": {
                        "timeRange": {
                            "from": (
                                scene.acquired_at - timedelta(minutes=10)
                            ).isoformat(),
                            "to": (
                                scene.acquired_at + timedelta(minutes=10)
                            ).isoformat(),
                        },
                        "maxCloudCoverage": 100,
                    },
                    "processing": {
                        "upsampling": "NEAREST",
                        "downsampling": "NEAREST",
                        "harmonizeValues": False,
                    },
                }
            ],
        },
        "output": {
            "width": 41,
            "height": 41,
            "responses": [
                {"identifier": "default", "format": {"type": "image/tiff"}},
                {"identifier": "userdata", "format": {"type": "application/json"}},
            ],
        },
        "evalscript": script,
    }


def unpack_response(raw, content_type):
    """Decode only two bounded in-memory parts; never extract provider paths."""
    parts = []
    try:
        if content_type.startswith("multipart/"):
            message = BytesParser(policy=policy.default).parsebytes(
                (
                    "Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n"
                ).encode()
                + raw
            )
            for part in message.iter_parts():
                if part.is_multipart():
                    raise ValueError("Nested multipart")
                parts.append((part.get_filename() or "", part.get_payload(decode=True)))
                if len(parts) > 2:
                    raise ValueError("Too many parts")
        else:
            # r: deliberately rejects compressed archives and their expansion.
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
                for member in archive:
                    if not member.isfile() or member.size > 1048576 or len(parts) >= 2:
                        raise ValueError("Unexpected archive member")
                    parts.append((member.name, archive.extractfile(member).read()))
        if len(parts) != 2:
            raise ValueError("Missing raster or metadata")
        rasters = [
            body for name, body in parts if name in {"default.tif", "default.tiff"}
        ]
        metadata = [body for name, body in parts if name == "userdata.json"]
        if (
            len(rasters) != 1
            or len(metadata) != 1
            or len(rasters[0]) > 1048576
            or len(metadata[0]) > 65536
        ):
            raise ValueError("Invalid parts")
        return rasters[0], json.loads(metadata[0])
    except (ValueError, TypeError, KeyError, tarfile.TarError, OSError):
        raise AcquisitionError("invalid_provider_response") from None


class CopernicusProvider:
    def __init__(self, client_id, client_secret, *, transport=None):
        if not client_id or not client_secret:
            raise AcquisitionError("provider_not_configured")
        self.client_id, self.client_secret = client_id, client_secret
        self.http = httpx.Client(
            timeout=httpx.Timeout(60, connect=10),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            headers={"Accept-Encoding": "identity"},
        )
        self.token, self.expires = None, 0
        self.deadline = time.monotonic() + 600
        self.downloaded = 0

    def close(self):
        self.http.close()

    def _request(
        self, url, *, json_body=None, form=None, authenticated=True, accept=None
    ):
        if time.monotonic() >= self.deadline:
            raise AcquisitionError("job_time_limit")
        headers = {"Authorization": "Bearer " + self._token()} if authenticated else {}
        if accept is not None:
            headers["Accept"] = accept
        try:
            with self.http.stream(
                "POST", url, json=json_body, data=form, headers=headers
            ) as response:
                if response.status_code != 200:
                    retry = response.status_code in {429, 500, 502, 503, 504}
                    code = "provider_busy" if retry else "provider_rejected"
                    raise AcquisitionError(code, retryable=retry)
                if (
                    response.headers.get("content-encoding", "identity").lower()
                    != "identity"
                ):
                    raise AcquisitionError("compressed_provider_response")
                length = response.headers.get("content-length")
                if length and (not length.isdigit() or int(length) > MAX_RESPONSE):
                    raise AcquisitionError("provider_response_limit")
                chunks, size = [], 0
                for chunk in response.iter_bytes(65536):
                    size += len(chunk)
                    self.downloaded += len(chunk)
                    if size > MAX_RESPONSE or self.downloaded > 24 * 1024 * 1024:
                        raise AcquisitionError("provider_response_limit")
                    if time.monotonic() >= self.deadline:
                        raise AcquisitionError("job_time_limit")
                    chunks.append(chunk)
                return b"".join(chunks), response.headers.get("content-type", "")
        except httpx.HTTPError:
            raise AcquisitionError("provider_network", retryable=True) from None

    def _token(self):
        if self.token and time.monotonic() < self.expires:
            return self.token
        raw, _ = self._request(
            TOKEN_URL,
            authenticated=False,
            form={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
        )
        try:
            data = json.loads(raw)
            token, lifetime = data["access_token"], int(data["expires_in"])
            if (
                not isinstance(token, str)
                or not 16 <= len(token) <= 16384
                or not 60 <= lifetime <= 86400
            ):
                raise ValueError("Invalid token")
            self.token, self.expires = token, time.monotonic() + lifetime - 30
            return token
        except (ValueError, KeyError, TypeError):
            raise AcquisitionError("invalid_token_response") from None

    def search(self, station, start, end):
        tz = ZoneInfo("America/Santiago")
        begin = datetime.combine(start, day_time(), tz).astimezone(timezone.utc)
        finish = datetime.combine(end + timedelta(days=1), day_time(), tz).astimezone(
            timezone.utc
        )
        point = station["point"]
        query = {
            "collections": ["sentinel-2-l2a"],
            "intersects": point,
            "datetime": begin.isoformat()
            + "/"
            + (finish - timedelta(seconds=1)).isoformat(),
            "limit": 100,
        }
        scenes, seen_cursors = {}, set()
        for _ in range(5):
            raw, _ = self._request(BASE + "/catalog/v1/search", json_body=query)
            try:
                data = json.loads(raw)
                features = data["features"]
                if not isinstance(features, list) or len(features) > 100:
                    raise ValueError("Invalid page")
                for feature in features:
                    props = feature["properties"]
                    scene = Scene(
                        feature["id"],
                        datetime.fromisoformat(
                            props["datetime"].replace("Z", "+00:00")
                        ),
                        float(props["eo:cloud_cover"]),
                    )
                    if not begin <= scene.acquired_at < finish:
                        raise ValueError("Wrong period")
                    if not shape(feature["geometry"]).covers(
                        Point(point["coordinates"])
                    ):
                        raise ValueError("Wrong location")
                    scenes[scene.id] = scene
                cursor = data.get("context", {}).get("next")
                if cursor is None:
                    return sorted(
                        scenes.values(),
                        key=lambda s: (s.acquired_at, s.id),
                        reverse=True,
                    )[:3]
                if (
                    isinstance(cursor, bool)
                    or not isinstance(cursor, (str, int))
                    or len(str(cursor)) > 1000
                    or str(cursor) in seen_cursors
                ):
                    raise ValueError("Invalid cursor")
                seen_cursors.add(str(cursor))
                query["next"] = cursor
            except (ValueError, KeyError, TypeError, AttributeError):
                raise AcquisitionError("invalid_catalog") from None
        raise AcquisitionError("catalog_page_limit")

    def acquire(self, station, scene):
        request = process_request(station, scene)
        # Process defaults to the first output (TIFF), even with userdata in the
        # request. Negotiate the archive explicitly to retain scene provenance.
        raw, content_type = self._request(
            BASE + "/process/v1", json_body=request, accept="application/tar"
        )
        raster_bytes, metadata = unpack_response(raw, content_type)
        if raster_bytes[:4] not in {b"II*\x00", b"MM\x00*"}:
            raise AcquisitionError("invalid_raster")
        product = scene.id.removesuffix(".SAFE")
        tiles = metadata.get("tiles", [])
        if (
            not isinstance(tiles, list)
            or len(tiles) != 1
            or not isinstance(tiles[0], dict)
        ):
            raise AcquisitionError("scene_mismatch")
        tile = tiles[0]
        paths = str(tile.get("dataPath", "")).split("/")
        if str(tile.get("productId", "")).removesuffix(".SAFE") != product and not any(
            p.removesuffix(".SAFE") == product for p in paths
        ):
            raise AcquisitionError("scene_mismatch")
        x, y, bounds = grid(*station["point"]["coordinates"])
        try:
            with rasterio.Env(GDAL_PAM_ENABLED="NO", GDAL_NUM_THREADS="1"):
                with MemoryFile(raster_bytes) as memory, memory.open(
                    driver="GTiff"
                ) as dataset:
                    if (
                        dataset.driver != "GTiff"
                        or dataset.count != 12
                        or dataset.width != 41
                        or dataset.height != 41
                        or dataset.crs.to_epsg() != EPSG
                        or dataset.transform.a != 20
                        or dataset.transform.e != -20
                        or dataset.transform.b != 0
                        or dataset.transform.d != 0
                        or any(
                            rows > 512 or cols > 512
                            for rows, cols in dataset.block_shapes
                        )
                        or not np.allclose(
                            tuple(dataset.bounds), bounds, rtol=0, atol=1e-4
                        )
                        or any(dtype != "float32" for dtype in dataset.dtypes)
                    ):
                        raise AcquisitionError("invalid_raster")
                    bands, quality = screen_pixels(
                        dataset.read(), x, y, dataset.transform
                    )
        except (rasterio.errors.RasterioError, AttributeError, ValueError):
            raise AcquisitionError("invalid_raster") from None
        return {
            "raster": raster_bytes,
            "raster_sha256": hashlib.sha256(raster_bytes).hexdigest(),
            "bands": bands,
            "quality": quality,
            "provenance": {
                "provider": "Copernicus Data Space / Sentinel Hub",
                "scene_id": scene.id,
                "service_version": str(metadata.get("serviceVersion", "unknown"))[:100],
                "request": request,
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
            },
        }
