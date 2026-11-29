"""Build a bounded, auditable bundle from the owner's original dataset and DGA ZIP.

Conversion-only dependencies: pyshp 3.1.9 and pyproj 3.7.2; not HTTP dependencies.
"""
import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path
from zipfile import ZipFile

METADATA = "https://geoportal.cl/geoportal/catalog/35252/catastro-de-lagos"
SOURCE_NAMES = {
    "LAGO HUILIPILUN": "Huilipilún", "LAGO VILLARRICA": "Villarrica", "LAGO BUDI": "Budi",
    "LAGO COLICO": "Colico", "LAGO CABURGA": "Caburga", "LAGO PANGUIPULLI": "Panguipulli",
    "LAGUNA PELLAIFA": "Pellaifa", "LAGO PIRIHUEICO": "Pirihueico", "LAGUNA PULLINGUE": "Pullinque",
    "LAGO CALAFQUEN": "Calafquén", "LAGUNA NELTUME": "Neltume", "LAGO RINIHUE": "Riñihue", "LAGO RANCO": "Ranco",
}
NORTH = {"Huilipilún", "Villarrica", "Budi", "Colico", "Caburga", "Tinquilco"}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows(path):
    if path.stat().st_size > 4_000_000:
        raise ValueError("CSV fuera del límite permitido.")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def number(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("El dataset contiene un valor no finito.")
    return result


def shorelines(path):
    import shapefile
    from pyproj import CRS, Transformer
    from shapely import transform
    from shapely.geometry import mapping, shape

    result = {}
    with ZipFile(path) as archive:
        if len(archive.infolist()) > 20 or sum(i.file_size for i in archive.infolist()) > 20_000_000:
            raise ValueError("El ZIP excede los límites de conversión.")
        crs = CRS.from_wkt(archive.read("Inventario_Lagos.prj").decode())
        if crs.to_epsg() != 32719:
            raise ValueError("CRS del catastro no reconocido.")
        project = Transformer.from_crs(crs, 4326, always_xy=True)
        reader = shapefile.Reader(shp=io.BytesIO(archive.read("Inventario_Lagos.shp")),
                                  shx=io.BytesIO(archive.read("Inventario_Lagos.shx")),
                                  dbf=io.BytesIO(archive.read("Inventario_Lagos.dbf")), encoding="utf-8")
        for record in reader.iterShapeRecords():
            attributes = record.record.as_dict()
            name = SOURCE_NAMES.get(attributes["NOMBRE"])
            if not name:
                continue
            geometry = transform(shape(record.shape.__geo_interface__), project.transform, interleaved=False)
            if name in result or not geometry.is_valid or geometry.is_empty:
                raise ValueError("Contorno duplicado o inválido.")
            result[name] = {"geometry": mapping(geometry), "source_name": attributes["NOMBRE"],
                            "source_id": int(attributes["NUM"]), "metadata_url": METADATA}
    if set(result) != set(SOURCE_NAMES.values()):
        raise ValueError("El catastro no contiene los trece contornos esperados.")
    return result


def tinquilco_shoreline(path):
    """Read a cached Nominatim result, selecting the water relation, never the street."""
    from shapely.geometry import shape

    if path.stat().st_size > 2_000_000:
        raise ValueError("La fuente de Tinquilco excede el límite permitido.")
    matches = [item for item in json.loads(path.read_text(encoding="utf-8"))
               if item.get("osm_type") == "relation" and item.get("osm_id") == 18458964
               and item.get("type") == "lake"]
    if len(matches) != 1:
        raise ValueError("La fuente no identifica inequívocamente el lago Tinquilco.")
    geometry = shape(matches[0]["geojson"])
    west, south, east, north = geometry.bounds
    if (geometry.geom_type not in {"Polygon", "MultiPolygon"} or not geometry.is_valid
            or geometry.is_empty or not (-71.75 < west < east < -71.70 and -39.19 < south < north < -39.15)):
        raise ValueError("El contorno de Tinquilco no es válido o está fuera de su ubicación.")
    return {"geometry": matches[0]["geojson"], "source_name": "Lago Tinquilco",
            "source_id": "relation/18458964", "metadata_url": "https://www.openstreetmap.org/relation/18458964",
            "attribution": "© OpenStreetMap contributors", "license": "ODbL-1.0",
            "license_url": "https://opendatacommons.org/licenses/odbl/1-0/",
            "retrieved_on": "2026-11-29", "source_sha256": digest(path)}


def build(source, archive, tinquilco):
    from application.backprop import stable_id
    from pyproj import Transformer
    from shapely import transform
    from shapely.geometry import Point, shape

    station_path = source / "aquabloom/estaciones.csv"
    sample_path = source / "aquabloom/mediciones_aquabloom.csv"
    paired_path = source / "aquabloom_mlp_backprop/resultados/datos_y_particiones.csv"
    model_path = source / "aquabloom_mlp_backprop/resultados/modelo_evaluado_127.json"
    manifest = json.loads((model_path.parent / "manifest_resultados.json").read_text(encoding="utf-8"))
    if digest(model_path) != manifest[model_path.name] or digest(paired_path) != manifest[paired_path.name]:
        raise ValueError("Los pesos o las particiones difieren del experimento auditado.")
    stations, original, paired = rows(station_path), rows(sample_path), rows(paired_path)
    if len(stations) != 39 or len(original) != 975 or len(paired) != 162:
        raise ValueError("Conteos del dataset original inesperados.")
    contours = shorelines(archive)
    contours["Tinquilco"] = tinquilco_shoreline(tinquilco)
    names = sorted({r["lago"] for r in original})
    if set(names) != {r["lago"] for r in stations} or len(names) != 14:
        raise ValueError("Lagos y estaciones no corresponden al dataset.")
    lakes = []
    for name in names:
        geometry = contours[name]["geometry"]
        description = "Catálogo real derivado de registros DGA del dataset AquaBloom; no acredita operación actual. "
        description += ("Contorno DGA/MOP, catastro 2020-09-01. " + METADATA if name != "Tinquilco" else
                        "Contorno © OpenStreetMap contributors, relación 18458964. ODbL 1.0: "
                        "https://www.openstreetmap.org/copyright. Consultado 2026-11-29.")
        lakes.append({"id": stable_id("lake/" + name), "dataset_name": name, "name": "Lago " + name,
                      "region": "La Araucanía y Los Ríos" if name == "Calafquén" else "La Araucanía" if name in NORTH else "Los Ríos",
                      "geom": geometry, "status": "active", "description": description,
                      "shoreline_source": contours.get(name) and {k: v for k, v in contours[name].items() if k != "geometry"}})
    canonical = []
    metric = Transformer.from_crs(4326, 32719, always_xy=True)
    for station in stations:
        lon, lat = number(station["longitud"]), number(station["latitud"])
        if not -76 < lon < -66 or not -56 < lat < -17:
            raise ValueError("Estación fuera de Chile; revisar los ejes.")
        outline = shape(contours[station["lago"]]["geometry"])
        point = Point(lon, lat)
        inside = outline.covers(point)
        distance = round(transform(outline, metric.transform, interleaved=False).distance(
            transform(point, metric.transform, interleaved=False)), 1)
        quality_note = (f" Fuera del contorno disponible, a {distance} m; requiere revisión cartográfica."
                        if not inside else "")
        canonical.append({"id": stable_id("station/" + station["estacion_id"]), "lake": station["lago"],
                          "code": station["estacion_id"], "name": station["estacion"],
                          "point": {"type": "Point", "coordinates": [lon, lat]}, "status": "active",
                          "description": "Registro histórico DGA del dataset original. Datum no declarado; WGS84 presunto. "
                                         "No se corrigieron ni desplazaron coordenadas para ajustar el contorno." + quality_note,
                          "shoreline_check": {"inside_or_boundary": inside, "distance_m": distance,
                                              "distance_crs": "EPSG:32719"}})
    if len({s["code"] for s in canonical}) != 39:
        raise ValueError("Estaciones duplicadas.")
    station_lakes = {s["code"]: s["lake"] for s in canonical}
    samples = []
    for sample in paired:
        if station_lakes.get(sample["estacion_id"]) != sample["lago"]:
            raise ValueError("Una muestra referencia una estación de otro lago.")
        samples.append({"muestra_id": sample["muestra_id"], "lago": sample["lago"],
                        "estacion_id": sample["estacion_id"], "latitude": number(sample["latitud"]),
                        "longitude": number(sample["longitud"]), "sample_date": sample["fecha_muestreo"],
                        "measured_value": number(sample["clorofila_a_ug_l"]), "scene_id": sample["scene_id"],
                        "acquired_at_utc": sample["acquired_at_utc"], "partition": sample["particion"],
                        "delta_days": int(sample["delta_dias"]),
                        "bands": {band: number(sample[band]) for band in ("B02_mediana", "B03_mediana", "B04_mediana", "B05_mediana", "B06_mediana")}})
    return {"schema": "aquabloom-real-dga-backprop-v1", "lakes": lakes, "stations": canonical, "samples": samples,
            "provenance": {"source": "Registros históricos DGA, dataset AquaBloom auditado",
                           "station_datum": "no_declarado; WGS84_presunto", "shoreline_source": METADATA,
                           "shoreline_date": "2020-09-01", "original_samples": 975, "paired_samples": 162,
                           "missing_shorelines": [],
                           "sha256": {"stations": digest(station_path), "original_samples": digest(sample_path),
                                      "paired_samples": digest(paired_path), "model": digest(model_path),
                                      "shorelines_zip": digest(archive), "tinquilco_osm": digest(tinquilco)}}}, model_path.read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--shorelines", type=Path, required=True)
    parser.add_argument("--tinquilco", type=Path, required=True, help="Cached Nominatim polygon GeoJSON response")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    bundle, model = build(args.source, args.shorelines, args.tinquilco)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "catalog.json").write_text(json.dumps(bundle, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    (args.output / "model.json").write_bytes(model)
    print(json.dumps({"lakes": len(bundle["lakes"]), "stations": len(bundle["stations"]),
                      "samples": len(bundle["samples"]), "missing_shorelines": bundle["provenance"]["missing_shorelines"]}))


if __name__ == "__main__":
    main()
