-- Additive, separately named tables; existing datasets, identities and files stay intact.
CREATE TABLE IF NOT EXISTS public.real_dataset_imports (
    id text PRIMARY KEY,
    checksum text NOT NULL,
    manifest jsonb NOT NULL,
    imported_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS scientific.backprop_models (
    id uuid PRIMARY KEY,
    version text UNIQUE NOT NULL,
    artifact jsonb NOT NULL,
    checksum text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS scientific.backprop_estimates (
    id uuid PRIMARY KEY,
    model_id uuid NOT NULL REFERENCES scientific.backprop_models(id),
    lake_id uuid NOT NULL REFERENCES public.lakes(id),
    station_id uuid NOT NULL REFERENCES public.stations(id),
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS backprop_estimates_lake ON scientific.backprop_estimates(lake_id);
