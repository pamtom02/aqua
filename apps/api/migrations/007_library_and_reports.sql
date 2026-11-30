-- Core pilot library: separate from Dataset and its publication workflow.
CREATE SCHEMA library;
CREATE TABLE library.resources (
    id uuid PRIMARY KEY,
    organization_id uuid NOT NULL REFERENCES public.organizations(id),
    owner_id uuid NOT NULL REFERENCES public.users(id),
    selected_version_id uuid,
    published_version_id uuid,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE library.versions (
    id uuid PRIMARY KEY,
    resource_id uuid NOT NULL REFERENCES library.resources(id),
    number integer NOT NULL CHECK(number>0),
    revision integer NOT NULL DEFAULT 1 CHECK(revision>0),
    status text NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','in_review','approved','rejected','published')),
    title text NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
    author text CHECK(length(author)<=200),
    resource_type text NOT NULL CHECK(resource_type IN ('article','report','protocol','data_reference')),
    license text NOT NULL CHECK(length(license) BETWEEN 1 AND 200),
    source_url text NOT NULL CHECK(length(source_url)<=2000),
    lake_id uuid NOT NULL REFERENCES public.lakes(id),
    visibility text NOT NULL CHECK(visibility IN ('private','organization','public')),
    description text NOT NULL DEFAULT '' CHECK(length(description)<=8000),
    created_by uuid NOT NULL REFERENCES public.users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    published_by uuid REFERENCES public.users(id),
    published_at timestamptz,
    UNIQUE(resource_id,number),
    UNIQUE(resource_id,id)
);
ALTER TABLE library.resources ADD CONSTRAINT selected_library_version
    FOREIGN KEY(id,selected_version_id) REFERENCES library.versions(resource_id,id) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE library.resources ADD CONSTRAINT published_library_version
    FOREIGN KEY(id,published_version_id) REFERENCES library.versions(resource_id,id) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE library.files (
    version_id uuid PRIMARY KEY REFERENCES library.versions(id),
    filename text NOT NULL,
    content_type text NOT NULL CHECK(content_type='text/plain; charset=utf-8'),
    checksum text NOT NULL CHECK(checksum ~ '^[a-f0-9]{64}$'),
    size integer NOT NULL CHECK(size BETWEEN 1 AND 1048576),
    content bytea NOT NULL CHECK(octet_length(content) BETWEEN 1 AND 1048576),
    CHECK(size=octet_length(content))
);
CREATE TABLE library.reviews (
    id uuid PRIMARY KEY,
    version_id uuid NOT NULL REFERENCES library.versions(id),
    version_revision integer NOT NULL,
    requested_by uuid NOT NULL REFERENCES public.users(id),
    requested_at timestamptz NOT NULL DEFAULT now(),
    status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected','withdrawn')),
    decided_by uuid REFERENCES public.users(id),
    decided_at timestamptz,
    reason text CHECK(length(reason)<=2000)
);
CREATE UNIQUE INDEX library_one_pending_review ON library.reviews(version_id) WHERE status='pending';
CREATE TABLE library.resource_reports (
    id uuid PRIMARY KEY,
    version_id uuid NOT NULL REFERENCES library.versions(id),
    reported_by uuid NOT NULL REFERENCES public.users(id),
    reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 2000),
    status text NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved')),
    resolved_by uuid REFERENCES public.users(id),
    resolution text CHECK(length(resolution)<=2000),
    created_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz
);
CREATE TABLE library.audit (
    id uuid PRIMARY KEY,
    organization_id uuid NOT NULL REFERENCES public.organizations(id),
    resource_id uuid NOT NULL REFERENCES library.resources(id),
    version_id uuid NOT NULL REFERENCES library.versions(id),
    actor_id uuid NOT NULL REFERENCES public.users(id),
    action text NOT NULL,
    correlation_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX library_audit_expiry ON library.audit(created_at);
CREATE INDEX pilot_report_audit_expiry ON public.audit_logs(created_at) WHERE resource_type='pilot_report';
CREATE INDEX library_resource_org ON library.resources(organization_id);
CREATE INDEX library_version_lake ON library.versions(lake_id,status,visibility);
CREATE TABLE scientific.pilot_reports (
    id uuid PRIMARY KEY,
    organization_id uuid NOT NULL REFERENCES public.organizations(id),
    owner_id uuid NOT NULL REFERENCES public.users(id),
    visibility text NOT NULL CHECK(visibility IN ('private','organization')),
    title text NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
    method text NOT NULL CHECK(length(method) BETWEEN 1 AND 8000),
    limitations text NOT NULL CHECK(length(limitations) BETWEEN 1 AND 8000),
    estimate_id uuid NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX pilot_reports_owner ON scientific.pilot_reports(organization_id,owner_id);

CREATE FUNCTION library.keep_published_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status='published' THEN
        RAISE EXCEPTION 'Published library versions are immutable';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER keep_published_library_version BEFORE UPDATE ON library.versions
    FOR EACH ROW EXECUTE FUNCTION library.keep_published_version();
CREATE FUNCTION library.keep_published_file() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS(SELECT 1 FROM library.versions WHERE id=OLD.version_id AND status='published') THEN
        RAISE EXCEPTION 'Published library files are immutable';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER keep_published_library_file BEFORE UPDATE ON library.files
    FOR EACH ROW EXECUTE FUNCTION library.keep_published_file();
