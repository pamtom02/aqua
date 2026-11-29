"""Construct traceable point estimates without inventing a lake-wide surface."""
from datetime import date, datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from domain.backprop import BackpropModel, NOTICE


def stable_id(key):
    return str(uuid5(NAMESPACE_URL, "https://aquabloom.example/real-dga/v1/" + key))


def build_estimates(artifact, samples, lake_ids, station_ids):
    model = BackpropModel(artifact)
    if len(samples) > 2000:
        raise ValueError("El conjunto excede el límite de inferencia.")
    result = []
    seen = set()
    for sample in samples:
        sample_id = sample["muestra_id"]
        if sample_id in seen:
            raise ValueError("La muestra está duplicada.")
        seen.add(sample_id)
        lake_id = lake_ids[sample["lago"]]
        station_id = station_ids[sample["estacion_id"]]
        observed_at = datetime.fromisoformat(sample["acquired_at_utc"].replace("Z", "+00:00"))
        if observed_at.utcoffset() is None:
            raise ValueError("La escena debe incluir zona horaria.")
        sample_date = date.fromisoformat(sample["sample_date"]).isoformat()
        prediction = model.predict(sample["bands"])
        warnings = [NOTICE, "Dispersión entre redes, no intervalo de confianza.",
                    "Coordenadas originales: datum no declarado; WGS84 presunto.",
                    f"Diferencia terreno/escena: {sample['delta_days']} días.",
                    "Partición original: " + sample["partition"] + "; no es una evaluación ciega nueva."]
        if prediction.outside_training_range:
            warnings.append("Bandas fuera del intervalo observado durante el ajuste.")
        if sample["lago"] == "Budi":
            warnings.append("Budi no estuvo representado en las 127 muestras de ajuste.")
        if prediction.value > artifact["training_target_range"][1]:
            warnings.append("Concentración fuera del rango objetivo observado durante el ajuste.")
        estimate = {
            "id": stable_id("estimate/" + model.version + "/" + sample_id),
            "lake_id": lake_id, "point_id": sample["estacion_id"],
            "latitude": sample["latitude"], "longitude": sample["longitude"],
            "value": prediction.value, "unit": "µg/L", "variable": "chlorophyll-a",
            "observed_at": observed_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "status": "experimental",
            "scene_id": sample["scene_id"], "model_id": stable_id("model/" + model.version),
            "model_version": model.version, "dataset_id": stable_id("dataset/dga"),
            "dataset_version": "dga-975-paired-162-v1", "warnings": warnings,
            "dispersion_between_networks": prediction.dispersion,
            "outside_training_range": prediction.outside_training_range,
            "sample_id": sample_id, "station_id": station_id,
        }
        measurement = {"id": sample_id, "lake_id": lake_id, "name": sample["estacion_id"],
                       "longitude": sample["longitude"], "latitude": sample["latitude"],
                       "value": sample["measured_value"], "unit": "µg/L", "variable": "chlorophyll-a",
                       "measured_at": sample_date,
                       "time_precision": "date", "warning": "Hora de muestreo no registrada."}
        result.append({"prediction": estimate, "measurement": measurement,
                       "bands": sample["bands"], "partition": sample["partition"]})
    return result
