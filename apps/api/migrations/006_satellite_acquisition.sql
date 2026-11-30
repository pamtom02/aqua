-- Durable jobs and bounded private raster evidence; no existing rows are replaced.
CREATE TABLE satellite.acquisition_jobs (
    id uuid PRIMARY KEY,
    lake_id uuid NOT NULL REFERENCES public.lakes(id),
    requested_by uuid REFERENCES public.users(id),
    idempotency_key uuid NOT NULL,
    peer_hash text NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','succeeded','failed')),
    attempts integer NOT NULL DEFAULT 0,
    lease_token uuid,
    lease_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    error_code text,
    summary jsonb,
    UNIQUE(requested_by, idempotency_key),
    CHECK (end_date >= start_date AND end_date - start_date <= 30)
);
CREATE INDEX acquisition_jobs_queue ON satellite.acquisition_jobs(status, created_at);
CREATE INDEX acquisition_jobs_rate ON satellite.acquisition_jobs(created_at, requested_by);
CREATE UNIQUE INDEX acquisition_active_lake ON satellite.acquisition_jobs(lake_id)
    WHERE status IN ('queued','running');
CREATE TABLE satellite.acquisition_results (
    id uuid PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES satellite.acquisition_jobs(id),
    station_id uuid NOT NULL REFERENCES public.stations(id),
    lake_id uuid NOT NULL REFERENCES public.lakes(id),
    scene_id text NOT NULL,
    processing_version text NOT NULL,
    acquired_at timestamptz NOT NULL,
    raster_sha256 text NOT NULL,
    raster bytea CHECK (octet_length(raster) <= 1048576),
    provenance jsonb NOT NULL,
    quality jsonb NOT NULL,
    prediction jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(station_id,scene_id,processing_version)
);
CREATE INDEX acquisition_results_lake ON satellite.acquisition_results(lake_id,acquired_at DESC);
CREATE INDEX acquisition_raster_expiry ON satellite.acquisition_results(created_at) WHERE raster IS NOT NULL;
CREATE TABLE satellite.acquisition_worker (
    id integer PRIMARY KEY CHECK (id=1),
    heartbeat_at timestamptz NOT NULL
);
