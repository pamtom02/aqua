"""Acquire, screen and infer through injected queue/provider/model boundaries."""

from application.backprop import stable_id
from domain.satellite_acquisition import PROCESSING_VERSION, new_estimate


def process_acquisition(job, repository, provider, model):
    results = []
    summary = {
        "stations": 0,
        "scenes_checked": 0,
        "estimates_created": 0,
        "quality_rejected": 0,
        "already_available": 0,
        "stations_without_scenes": 0,
    }
    for station in repository.stations(job["lake_id"]):
        repository.heartbeat()
        summary["stations"] += 1
        scenes = provider.search(station, job["start_date"], job["end_date"])
        if not scenes:
            summary["stations_without_scenes"] += 1
        for scene in scenes:
            repository.heartbeat()
            summary["scenes_checked"] += 1
            if repository.exists(station["id"], scene.id):
                summary["already_available"] += 1
                continue
            result = provider.acquire(station, scene)
            identity = stable_id(
                f"acquisition/{PROCESSING_VERSION}/{station['id']}/{scene.id}"
            )
            prediction = None
            if result["quality"]["accepted"]:
                prediction = new_estimate(
                    model,
                    station,
                    scene,
                    result["bands"],
                    result["quality"],
                    result["raster_sha256"],
                    stable_id("model/" + model.version),
                    identity,
                )
                summary["estimates_created"] += 1
            else:
                summary["quality_rejected"] += 1
            results.append(
                {
                    **result,
                    "id": identity,
                    "station_id": station["id"],
                    "scene": scene,
                    "prediction": prediction,
                }
            )
    repository.finish(job, results, summary)
    return summary
