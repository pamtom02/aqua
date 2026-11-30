"""PostgreSQL durable queue, leases, quotas and atomic acquisition publication."""

from uuid import uuid4
from datetime import date, datetime

from psycopg.types.json import Jsonb

from domain.satellite_acquisition import AcquisitionError, PROCESSING_VERSION

QUEUE_LOCK = 761229006


class JobConflict(Exception):
    pass


class JobLimit(Exception):
    pass


class LakeUnavailable(Exception):
    pass


def public_job(row):
    result = {}
    for key in (
        "id",
        "lake_id",
        "start_date",
        "end_date",
        "status",
        "created_at",
        "finished_at",
        "error_code",
        "summary",
    ):
        value = row[key]
        if isinstance(value, (date, datetime)):
            value = value.isoformat()
        elif key in {"id", "lake_id"}:
            value = str(value)
        result[key] = value
    return result


class SatelliteJobs:
    def __init__(self, database):
        self.database = database

    def ready(self):
        with self.database.connection() as connection:
            return bool(connection.execute("""SELECT 1 FROM satellite.acquisition_worker
                WHERE id=1 AND heartbeat_at>now()-interval '2 minutes'""").fetchone())

    def heartbeat(self):
        with self.database.connection() as connection:
            connection.execute("""UPDATE satellite.acquisition_results SET raster=NULL
                WHERE created_at<now()-interval '30 days' AND raster IS NOT NULL""")
            connection.execute("""UPDATE satellite.acquisition_jobs SET peer_hash=''
                WHERE created_at<now()-interval '1 day' AND peer_hash<>''""")
            connection.execute(
                """UPDATE satellite.acquisition_jobs SET requested_by=NULL
                WHERE created_at<now()-interval '90 days' AND requested_by IS NOT NULL"""
            )
            connection.execute(
                """INSERT INTO satellite.acquisition_worker(id,heartbeat_at) VALUES(1,now())
                ON CONFLICT(id) DO UPDATE SET heartbeat_at=now()"""
            )

    def submit(self, lake_id, user_id, key, peer_hash, start, end):
        with self.database.connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (QUEUE_LOCK,))
            prior = connection.execute(
                """SELECT * FROM satellite.acquisition_jobs
                WHERE requested_by=%s AND idempotency_key=%s""",
                (user_id, key),
            ).fetchone()
            if prior:
                if (
                    str(prior["lake_id"]) != str(lake_id)
                    or prior["start_date"] != start
                    or prior["end_date"] != end
                ):
                    raise JobConflict()
                return public_job(prior)
            lake = connection.execute(
                "SELECT status FROM public.lakes WHERE id=%s", (lake_id,)
            ).fetchone()
            if not lake or lake["status"] != "active":
                raise LakeUnavailable()
            active = connection.execute(
                """SELECT id FROM satellite.acquisition_jobs
                WHERE lake_id=%s AND status IN ('queued','running')""",
                (lake_id,),
            ).fetchone()
            if active:
                raise JobConflict()
            counts = connection.execute(
                """SELECT count(*) FILTER (WHERE created_at>now()-interval '1 day') AS daily,
                count(*) FILTER (WHERE requested_by=%s AND created_at>now()-interval '1 day') AS account,
                count(*) FILTER (WHERE peer_hash=%s AND created_at>now()-interval '1 day') AS peer,
                count(*) FILTER (WHERE status IN ('queued','running')) AS pending
                FROM satellite.acquisition_jobs WHERE created_at>now()-interval '1 day'
                    OR status IN ('queued','running')""",
                (user_id, peer_hash),
            ).fetchone()
            if (
                counts["daily"] >= 24
                or counts["account"] >= 4
                or counts["peer"] >= 8
                or counts["pending"] >= 8
            ):
                raise JobLimit()
            row = connection.execute(
                """INSERT INTO satellite.acquisition_jobs
                (id,lake_id,requested_by,idempotency_key,peer_hash,start_date,end_date)
                VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (uuid4(), lake_id, user_id, key, peer_hash, start, end),
            ).fetchone()
            return public_job(row)

    def list(self, lake_id):
        with self.database.connection() as connection:
            rows = connection.execute(
                """SELECT j.* FROM satellite.acquisition_jobs j
                JOIN public.lakes l ON l.id=j.lake_id
                WHERE j.lake_id=%s AND l.status='active' ORDER BY j.created_at DESC LIMIT 20""",
                (lake_id,),
            ).fetchall()
            return [public_job(row) for row in rows]

    def claim(self):
        with self.database.connection() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (QUEUE_LOCK,))
            connection.execute("""UPDATE satellite.acquisition_jobs SET status='failed',
                error_code='worker_interrupted',finished_at=now(),lease_token=NULL,lease_until=NULL
                WHERE status='running' AND lease_until<now() AND attempts>=3""")
            if connection.execute("""SELECT 1 FROM satellite.acquisition_jobs
                WHERE status='running' AND lease_until>=now()""").fetchone():
                return None
            row = connection.execute("""SELECT * FROM satellite.acquisition_jobs
                WHERE status='queued' OR (status='running' AND lease_until<now() AND attempts<3)
                ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1""").fetchone()
            if row is None:
                return None
            return connection.execute(
                """UPDATE satellite.acquisition_jobs SET status='running',
                attempts=attempts+1,lease_token=%s,lease_until=now()+interval '15 minutes'
                WHERE id=%s RETURNING *""",
                (uuid4(), row["id"]),
            ).fetchone()

    def stations(self, lake_id):
        with self.database.connection() as connection:
            rows = connection.execute(
                """SELECT s.id,s.lake_id,s.code,s.point,l.name AS lake_name
                FROM public.stations s JOIN public.lakes l ON l.id=s.lake_id
                WHERE s.lake_id=%s AND s.status='active' AND l.status='active'
                ORDER BY s.id LIMIT 21""",
                (lake_id,),
            ).fetchall()
        if not rows or len(rows) > 20:
            raise AcquisitionError("station_count_limit")
        for row in rows:
            try:
                lon, lat = row["point"]["coordinates"]
                if (
                    row["point"]["type"] != "Point"
                    or not -76 < lon < -66
                    or not -56 < lat < -17
                ):
                    raise ValueError("Coordinates")
            except (ValueError, TypeError, KeyError):
                raise AcquisitionError("invalid_station") from None
        return rows

    def exists(self, station_id, scene_id):
        with self.database.connection() as connection:
            return bool(
                connection.execute(
                    """SELECT 1 FROM satellite.acquisition_results
                WHERE station_id=%s AND scene_id=%s AND processing_version=%s""",
                    (station_id, scene_id, PROCESSING_VERSION),
                ).fetchone()
            )

    def finish(self, job, results, summary):
        with self.database.connection() as connection:
            lease = connection.execute(
                """SELECT 1 FROM satellite.acquisition_jobs
                WHERE id=%s AND status='running' AND lease_token=%s AND lease_until>now()
                FOR UPDATE""",
                (job["id"], job["lease_token"]),
            ).fetchone()
            if not lease:
                raise AcquisitionError("lease_lost")
            lake = connection.execute(
                "SELECT status FROM public.lakes WHERE id=%s", (job["lake_id"],)
            ).fetchone()
            if not lake or lake["status"] != "active":
                raise AcquisitionError("lake_unavailable")
            # All writers pass the single-worker lease. Expire bytes, keep hashes
            # and quality evidence, and enforce a 1 GiB evidence ceiling.
            connection.execute(
                "UPDATE satellite.acquisition_results SET raster=NULL WHERE created_at<now()-interval '30 days' AND raster IS NOT NULL"
            )
            used = connection.execute(
                "SELECT coalesce(sum(octet_length(raster)),0) AS bytes FROM satellite.acquisition_results"
            ).fetchone()["bytes"]
            if used + sum(len(result["raster"]) for result in results) > 1024**3:
                raise AcquisitionError("storage_limit")
            for result in results:
                valid_station = connection.execute(
                    """SELECT 1 FROM public.stations
                    WHERE id=%s AND lake_id=%s AND status='active'""",
                    (result["station_id"], job["lake_id"]),
                ).fetchone()
                if not valid_station:
                    raise AcquisitionError("station_unavailable")
                connection.execute(
                    """INSERT INTO satellite.acquisition_results
                    (id,job_id,station_id,lake_id,scene_id,processing_version,acquired_at,
                     raster_sha256,raster,provenance,quality,prediction)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(station_id,scene_id,processing_version) DO NOTHING""",
                    (
                        result["id"],
                        job["id"],
                        result["station_id"],
                        job["lake_id"],
                        result["scene"].id,
                        PROCESSING_VERSION,
                        result["scene"].acquired_at,
                        result["raster_sha256"],
                        result["raster"],
                        Jsonb(result["provenance"]),
                        Jsonb(result["quality"]),
                        Jsonb(result["prediction"]) if result["prediction"] else None,
                    ),
                )
            connection.execute(
                """UPDATE satellite.acquisition_jobs SET status='succeeded',summary=%s,
                finished_at=now(),error_code=NULL,lease_token=NULL,lease_until=NULL WHERE id=%s""",
                (Jsonb(summary), job["id"]),
            )

    def fail(self, job, error):
        with self.database.connection() as connection:
            # Keep the lease for a short cooldown when retrying; the next claim
            # rechecks its token. A stale worker cannot overwrite a newer claim.
            retry = error.retryable and job["attempts"] < 3
            connection.execute(
                """UPDATE satellite.acquisition_jobs SET
                status=%s,error_code=%s,finished_at=CASE WHEN %s THEN NULL ELSE now() END,
                lease_until=CASE WHEN %s THEN now()+interval '1 minute' ELSE NULL END
                WHERE id=%s AND status='running' AND lease_token=%s""",
                (
                    "running" if retry else "failed",
                    error.code,
                    retry,
                    retry,
                    job["id"],
                    job["lease_token"],
                ),
            )
