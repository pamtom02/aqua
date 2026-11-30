"""Verified bundled input and additive PostgreSQL import; no network or credentials."""
import hashlib
import json
from pathlib import Path

from psycopg.types.json import Jsonb
from shapely.geometry import shape

from application.backprop import build_estimates, stable_id
from domain.backprop import BackpropModel

BUNDLE = Path(__file__).resolve().parents[1] / "resources" / "real-dga-v1"
IMPORT_ID = stable_id("dataset/dga")


def load_bundle(directory=BUNDLE):
    catalog_path, model_path = directory / "catalog.json", directory / "model.json"
    if catalog_path.stat().st_size > 4_000_000 or model_path.stat().st_size > 100_000:
        raise ValueError("Los artefactos exceden los límites admitidos.")
    catalog_bytes, model_bytes = catalog_path.read_bytes(), model_path.read_bytes()
    catalog, model = json.loads(catalog_bytes), json.loads(model_bytes)
    if catalog.get("schema") != "aquabloom-real-dga-backprop-v1":
        raise ValueError("Versión del conjunto no reconocida.")
    if hashlib.sha256(model_bytes).hexdigest() != catalog["provenance"]["sha256"]["model"]:
        raise ValueError("El modelo no coincide con su procedencia.")
    BackpropModel(model)
    if (len(catalog["lakes"]), len(catalog["stations"]), len(catalog["samples"])) != (14, 39, 162):
        raise ValueError("Conteos inesperados; no se importó el conjunto.")
    names = {lake["dataset_name"] for lake in catalog["lakes"]}
    if len(names) != 14 or len({s["code"] for s in catalog["stations"]}) != 39:
        raise ValueError("Identidades duplicadas en el conjunto.")
    for lake in catalog["lakes"]:
        geometry = shape(lake["geom"])
        if geometry.is_empty or not geometry.is_valid or geometry.geom_type not in {"Polygon", "MultiPolygon"}:
            raise ValueError("Geometría lacustre inválida.")
        if not lake.get("shoreline_source", {}).get("metadata_url"):
            raise ValueError("El contorno requiere procedencia explícita.")
        west, south, east, north = geometry.bounds
        if not (-76 < west < east < -66 and -56 < south < north < -17):
            raise ValueError("Contorno fuera de Chile; revisar los ejes.")
    stations = {s["code"]: s for s in catalog["stations"]}
    for station in stations.values():
        if station["lake"] not in names or station["point"]["type"] != "Point":
            raise ValueError("Relación de estación no válida.")
        lon, lat = station["point"]["coordinates"]
        if not -76 < lon < -66 or not -56 < lat < -17:
            raise ValueError("Coordenadas fuera del ámbito geográfico.")
    for sample in catalog["samples"]:
        if stations[sample["estacion_id"]]["lake"] != sample["lago"]:
            raise ValueError("Muestra de otro lago.")
    checksum = hashlib.sha256(catalog_bytes + b"\0" + model_bytes).hexdigest()
    return catalog, model, checksum


def import_dataset(connection, directory=BUNDLE):
    """Use a dict-row psycopg connection; atomic, repeatable and preserves edits."""
    catalog, model, checksum = load_bundle(directory)
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(761229001)")
        prior = connection.execute("SELECT checksum FROM public.real_dataset_imports WHERE id=%s", (IMPORT_ID,)).fetchone()
        if prior:
            if prior["checksum"] != checksum:
                raise ValueError("El conjunto ya importado cambió; necesita una nueva versión explícita.")
            return {"already_imported": True, "lakes": 0, "stations": 0, "estimates": 0}
        counts = {"already_imported": False, "lakes": 0, "stations": 0, "estimates": 0}
        lake_ids, station_ids = {}, {}
        for lake in catalog["lakes"]:
            existing = connection.execute("SELECT id,name FROM public.lakes WHERE id=%s OR name=%s FOR UPDATE",
                                          (lake["id"], lake["name"])).fetchall()
            if len(existing) > 1 or (existing and existing[0]["name"] != lake["name"]):
                raise ValueError("Conflicto de identidad de lago; no se reemplazó ningún registro.")
            if existing:
                lake_ids[lake["dataset_name"]] = str(existing[0]["id"])
                continue
            connection.execute("INSERT INTO public.lakes(id,name,region,description,geom,status) VALUES(%s,%s,%s,%s,%s,%s)",
                               (lake["id"], lake["name"], lake["region"], lake["description"], Jsonb(lake["geom"]), lake["status"]))
            lake_ids[lake["dataset_name"]] = lake["id"]
            counts["lakes"] += 1
        for station in catalog["stations"]:
            lake_id = lake_ids[station["lake"]]
            existing = connection.execute("SELECT id,lake_id,code FROM public.stations WHERE id=%s OR (lake_id=%s AND code=%s) FOR UPDATE",
                                          (station["id"], lake_id, station["code"])).fetchall()
            if len(existing) > 1 or (existing and (str(existing[0]["lake_id"]) != lake_id or existing[0]["code"] != station["code"])):
                raise ValueError("Conflicto de identidad de estación.")
            if existing:
                station_ids[station["code"]] = str(existing[0]["id"])
                continue
            connection.execute("INSERT INTO public.stations(id,lake_id,code,name,point,description,status) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                               (station["id"], lake_id, station["code"], station["name"], Jsonb(station["point"]), station["description"], station["status"]))
            station_ids[station["code"]] = station["id"]
            counts["stations"] += 1
        model_id = stable_id("model/" + model["version"])
        connection.execute("INSERT INTO scientific.backprop_models(id,version,artifact,checksum) VALUES(%s,%s,%s,%s)",
                           (model_id, model["version"], Jsonb(model), catalog["provenance"]["sha256"]["model"]))
        for item in build_estimates(model, catalog["samples"], lake_ids, station_ids):
            estimate = item["prediction"]
            connection.execute("INSERT INTO scientific.backprop_estimates(id,model_id,lake_id,station_id,payload) VALUES(%s,%s,%s,%s,%s)",
                               (estimate["id"], model_id, estimate["lake_id"], estimate["station_id"], Jsonb(item)))
            counts["estimates"] += 1
        connection.execute("INSERT INTO public.real_dataset_imports(id,checksum,manifest) VALUES(%s,%s,%s)",
                           (IMPORT_ID, checksum, Jsonb({**catalog["provenance"], "lake_ids": lake_ids, "station_ids": station_ids, "counts": counts})))
        return counts


class PostgresBackpropResults:
    def __init__(self, database):
        self.database = database

    def estimates(self, lake_id, *, include_satellite=False):
        with self.database.connection() as connection:
            lake = connection.execute("SELECT status FROM public.lakes WHERE id=%s", (str(lake_id),)).fetchone()
            if not lake or lake["status"] != "active":
                return None
            rows = connection.execute("SELECT payload FROM scientific.backprop_estimates WHERE lake_id=%s ORDER BY id LIMIT 2000", (str(lake_id),)).fetchall()
            acquired = []
            if include_satellite:
                acquired = connection.execute("""SELECT prediction FROM satellite.acquisition_results
                    WHERE lake_id=%s AND prediction IS NOT NULL ORDER BY acquired_at DESC,id LIMIT 500""", (str(lake_id),)).fetchall()
        return {"items": [r["prediction"] for r in acquired] + [r["payload"]["prediction"] for r in rows],
                "measurements": [r["payload"]["measurement"] for r in rows],
                "model_status": "experimental", "scope": "historical_and_satellite_points" if acquired else "historical_dataset_points"}
