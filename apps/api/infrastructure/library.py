"""Parameterized library persistence. A transaction is the use-case boundary."""

from contextlib import contextmanager
from datetime import date, datetime
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from domain.library import LibraryConflict, LibraryMissing
from domain.backprop import BackpropModel
from domain.pilot_reports import reference_metrics
from infrastructure.real_dataset import load_bundle

WRITE_LOCK = 761229007
VERSION_FIELDS = (
    "title",
    "author",
    "resource_type",
    "license",
    "source_url",
    "lake_id",
    "visibility",
    "description",
)


def public_value(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {key: public_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [public_value(item) for item in value]
    return value


class LibraryStore:
    def __init__(self, database):
        self.database = database

    @contextmanager
    def transaction(self, *, write=False):
        with self.database.connection() as connection:
            if write:
                connection.execute("SELECT pg_advisory_xact_lock(%s)", (WRITE_LOCK,))
                connection.execute(
                    "DELETE FROM library.audit WHERE created_at<now()-interval '90 days'"
                )
                connection.execute(
                    "DELETE FROM public.audit_logs WHERE resource_type='pilot_report' AND created_at<now()-interval '90 days'"
                )
            yield LibraryTransaction(connection)


class LibraryTransaction:
    def __init__(self, connection):
        self.connection = connection

    def member_role(self, organization_id, actor_id):
        row = self.connection.execute(
            """SELECT m.role FROM public.memberships m
            JOIN public.organizations o ON o.id=m.organization_id AND o.status='active'
            WHERE m.organization_id=%s AND m.user_id=%s AND m.status='active' """,
            (organization_id, actor_id),
        ).fetchone()
        return row["role"] if row else None

    def resource(self, resource_id):
        row = self.connection.execute(
            """SELECT r.* FROM library.resources r
            JOIN public.organizations o ON o.id=r.organization_id AND o.status='active'
            WHERE r.id=%s""",
            (resource_id,),
        ).fetchone()
        if not row:
            raise LibraryMissing()
        return row

    def version(self, resource_id, version_id):
        row = self.connection.execute(
            "SELECT * FROM library.versions WHERE resource_id=%s AND id=%s",
            (resource_id, version_id),
        ).fetchone()
        if not row:
            raise LibraryMissing()
        return row

    def lake_exists(self, lake_id):
        return bool(
            self.connection.execute(
                "SELECT 1 FROM public.lakes WHERE id=%s AND status='active'", (lake_id,)
            ).fetchone()
        )

    def resource_count(self, organization_id):
        return self.connection.execute(
            "SELECT count(*) AS n FROM library.resources WHERE organization_id=%s",
            (organization_id,),
        ).fetchone()["n"]

    def create_resource(self, organization_id, actor_id):
        return self.connection.execute(
            """INSERT INTO library.resources(id,organization_id,owner_id)
            VALUES(%s,%s,%s) RETURNING *""",
            (uuid4(), organization_id, actor_id),
        ).fetchone()

    def create_version(self, resource, actor_id, data):
        row = self.connection.execute(
            """INSERT INTO library.versions
            (id,resource_id,number,title,author,resource_type,license,source_url,lake_id,visibility,description,created_by)
            SELECT %s,%s,coalesce(max(number),0)+1,%s,%s,%s,%s,%s,%s,%s,%s,%s
            FROM library.versions WHERE resource_id=%s RETURNING *""",
            (
                uuid4(),
                resource["id"],
                *(data[name] for name in VERSION_FIELDS),
                actor_id,
                resource["id"],
            ),
        ).fetchone()
        self.connection.execute(
            "UPDATE library.resources SET selected_version_id=%s WHERE id=%s",
            (row["id"], resource["id"]),
        )
        return row

    def edit_version(self, version, data):
        return self.connection.execute(
            """UPDATE library.versions SET title=%s,author=%s,resource_type=%s,
            license=%s,source_url=%s,lake_id=%s,visibility=%s,description=%s,
            revision=revision+1,status='draft' WHERE id=%s RETURNING *""",
            (*(data[name] for name in VERSION_FIELDS), version["id"]),
        ).fetchone()

    def file(self, version_id, *, include_content=False):
        fields = (
            "filename,content_type,checksum,size,content"
            if include_content
            else "filename,content_type,checksum,size"
        )
        return self.connection.execute(
            "SELECT " + fields + " FROM library.files WHERE version_id=%s",
            (version_id,),
        ).fetchone()

    def storage_usage(self, organization_id):
        return self.connection.execute(
            """SELECT coalesce(sum(f.size),0) AS total,
            coalesce(sum(f.size) FILTER (WHERE r.organization_id=%s),0) AS organization
            FROM library.files f JOIN library.versions v ON v.id=f.version_id
            JOIN library.resources r ON r.id=v.resource_id""",
            (organization_id,),
        ).fetchone()

    def save_file(self, version_id, metadata, content):
        self.connection.execute(
            """INSERT INTO library.files(version_id,filename,content_type,checksum,size,content)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(version_id) DO UPDATE SET
            filename=excluded.filename,content_type=excluded.content_type,checksum=excluded.checksum,
            size=excluded.size,content=excluded.content""",
            (
                version_id,
                metadata["filename"],
                metadata["content_type"],
                metadata["checksum"],
                metadata["size"],
                content,
            ),
        )
        return self.connection.execute(
            "UPDATE library.versions SET revision=revision+1,status='draft' WHERE id=%s RETURNING *",
            (version_id,),
        ).fetchone()

    def create_review(self, version, actor_id):
        row = self.connection.execute(
            """INSERT INTO library.reviews(id,version_id,version_revision,requested_by)
            VALUES(%s,%s,%s,%s) RETURNING *""",
            (uuid4(), version["id"], version["revision"], actor_id),
        ).fetchone()
        self.connection.execute(
            "UPDATE library.versions SET status='in_review' WHERE id=%s",
            (version["id"],),
        )
        return row

    def remove_file(self, version_id):
        self.connection.execute(
            "DELETE FROM library.files WHERE version_id=%s", (version_id,)
        )
        self.connection.execute(
            "UPDATE library.versions SET revision=revision+1,status='draft' WHERE id=%s",
            (version_id,),
        )

    def review(self, review_id):
        row = self.connection.execute(
            """SELECT r.*,v.resource_id FROM library.reviews r
            JOIN library.versions v ON v.id=r.version_id WHERE r.id=%s""",
            (review_id,),
        ).fetchone()
        if not row:
            raise LibraryMissing()
        return row

    def decide_review(self, review, actor_id, decision, reason):
        row = self.connection.execute(
            """UPDATE library.reviews SET status=%s,decided_by=%s,
            decided_at=now(),reason=%s WHERE id=%s RETURNING *""",
            (decision, actor_id, reason, review["id"]),
        ).fetchone()
        self.connection.execute(
            "UPDATE library.versions SET status=%s WHERE id=%s",
            (decision, review["version_id"]),
        )
        return row

    def withdraw(self, version_id):
        self.connection.execute(
            "UPDATE library.reviews SET status='withdrawn' WHERE version_id=%s AND status='pending'",
            (version_id,),
        )
        return self.connection.execute(
            "UPDATE library.versions SET status='draft',revision=revision+1 WHERE id=%s RETURNING *",
            (version_id,),
        ).fetchone()

    def publish(self, resource, version, actor_id):
        row = self.connection.execute(
            "UPDATE library.versions SET status='published',published_by=%s,published_at=now() WHERE id=%s RETURNING *",
            (actor_id, version["id"]),
        ).fetchone()
        self.connection.execute(
            "UPDATE library.resources SET published_version_id=%s WHERE id=%s",
            (version["id"], resource["id"]),
        )
        return row

    def reviews(self, version_id):
        return self.connection.execute(
            "SELECT * FROM library.reviews WHERE version_id=%s ORDER BY requested_at DESC LIMIT 100",
            (version_id,),
        ).fetchall()

    def versions(self, resource_id):
        return self.connection.execute(
            "SELECT * FROM library.versions WHERE resource_id=%s ORDER BY number DESC LIMIT 100",
            (resource_id,),
        ).fetchall()

    def list_resources(self, actor_id, user_role, lake_id, limit, offset):
        # Apply visibility before pagination so inaccessible rows cannot leak
        # through counts, identifiers, or empty pages.
        return self.connection.execute(
            """SELECT v.*,r.organization_id,r.owner_id,
            r.selected_version_id,r.published_version_id,count(*) OVER() AS total
            FROM library.resources r
            JOIN public.organizations o ON o.id=r.organization_id AND o.status='active'
            LEFT JOIN public.memberships m ON m.organization_id=r.organization_id AND m.user_id=%s AND m.status='active'
            JOIN library.versions v ON v.id=CASE
                WHEN m.id IS NOT NULL AND (r.owner_id=%s OR m.role='admin' OR %s IN ('supervisor','administrador','admin'))
                THEN r.selected_version_id ELSE r.published_version_id END
            WHERE (v.status='published' AND (v.visibility='public' OR (v.visibility='organization' AND m.id IS NOT NULL))
                OR (m.id IS NOT NULL AND (r.owner_id=%s OR m.role='admin' OR %s IN ('supervisor','administrador','admin'))))
                AND (%s::uuid IS NULL OR v.lake_id=%s)
            ORDER BY r.created_at DESC,r.id LIMIT %s OFFSET %s""",
            (
                actor_id,
                actor_id,
                user_role,
                actor_id,
                user_role,
                lake_id,
                lake_id,
                limit,
                offset,
            ),
        ).fetchall()

    def audit(self, resource, version, actor_id, action, correlation_id):
        self.connection.execute(
            """INSERT INTO library.audit
            (id,organization_id,resource_id,version_id,actor_id,action,correlation_id)
            VALUES(%s,%s,%s,%s,%s,%s,%s)""",
            (
                uuid4(),
                resource["organization_id"],
                resource["id"],
                version["id"],
                actor_id,
                action,
                correlation_id,
            ),
        )

    def audit_entries(self, resource_id):
        return self.connection.execute(
            "SELECT * FROM library.audit WHERE resource_id=%s ORDER BY created_at DESC LIMIT 100",
            (resource_id,),
        ).fetchall()

    def create_resource_report(self, version_id, actor_id, reason):
        count = self.connection.execute(
            "SELECT count(*) AS n FROM library.resource_reports WHERE version_id=%s",
            (version_id,),
        ).fetchone()["n"]
        if count >= 100:
            raise LibraryConflict(
                "La versión alcanzó el límite de cien reportes de moderación."
            )
        return self.connection.execute(
            """INSERT INTO library.resource_reports(id,version_id,reported_by,reason)
            VALUES(%s,%s,%s,%s) RETURNING *""",
            (uuid4(), version_id, actor_id, reason),
        ).fetchone()

    def resource_report(self, report_id):
        row = self.connection.execute(
            """SELECT p.*,v.resource_id FROM library.resource_reports p
            JOIN library.versions v ON v.id=p.version_id WHERE p.id=%s""",
            (report_id,),
        ).fetchone()
        if not row:
            raise LibraryMissing()
        return row

    def resolve_resource_report(self, report_id, actor_id, reason):
        return self.connection.execute(
            """UPDATE library.resource_reports SET status='resolved',
            resolved_by=%s,resolution=%s,resolved_at=now() WHERE id=%s RETURNING *""",
            (actor_id, reason, report_id),
        ).fetchone()

    def list_resource_reports(self, resource_id):
        return self.connection.execute(
            """SELECT p.* FROM library.resource_reports p
            JOIN library.versions v ON v.id=p.version_id WHERE v.resource_id=%s ORDER BY p.created_at DESC LIMIT 100""",
            (resource_id,),
        ).fetchall()

    def resource_for_version(self, version_id):
        row = self.connection.execute(
            "SELECT resource_id FROM library.versions WHERE id=%s", (version_id,)
        ).fetchone()
        if not row:
            raise LibraryMissing()
        return self.resource(row["resource_id"])

    def estimate(self, estimate_id):
        historical = self.connection.execute(
            """SELECT e.payload FROM scientific.backprop_estimates e
            JOIN public.lakes l ON l.id=e.lake_id AND l.status='active' WHERE e.id=%s""",
            (estimate_id,),
        ).fetchone()
        if historical:
            result = dict(historical["payload"])
            catalog, artifact, _ = load_bundle()
            if result["prediction"].get("model_version") == artifact["version"]:
                model = BackpropModel(artifact)
                samples = [
                    sample
                    for sample in catalog["samples"]
                    if sample["partition"] == "prueba_temporal"
                ]
                result["metrics"] = reference_metrics(
                    [sample["measured_value"] for sample in samples],
                    [model.predict(sample["bands"]).value for sample in samples],
                )
                result["metrics_scope"] = (
                    "Reproducción de la partición temporal histórica de 35 muestras del modelo; no es una evaluación externa nueva ni precisión del punto consultado."
                )
            return result
        acquisition = self.connection.execute(
            """SELECT a.prediction,a.job_id FROM satellite.acquisition_results a
            JOIN public.lakes l ON l.id=a.lake_id AND l.status='active'
            WHERE a.id=%s AND a.prediction IS NOT NULL""",
            (estimate_id,),
        ).fetchone()
        return acquisition

    def pilot_report_count(self, organization_id):
        return self.connection.execute(
            "SELECT count(*) AS n FROM scientific.pilot_reports WHERE organization_id=%s",
            (organization_id,),
        ).fetchone()["n"]

    def create_pilot_report(self, report_id, actor_id, data, payload):
        return self.connection.execute(
            """INSERT INTO scientific.pilot_reports
            (id,organization_id,owner_id,visibility,title,method,limitations,estimate_id,payload)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (
                report_id,
                data["organization_id"],
                actor_id,
                data["visibility"],
                data["title"],
                data["method"],
                data["limitations"],
                data["estimate_id"],
                Jsonb(public_value(payload)),
            ),
        ).fetchone()

    def pilot_report(self, report_id):
        row = self.connection.execute(
            "SELECT * FROM scientific.pilot_reports WHERE id=%s", (report_id,)
        ).fetchone()
        if not row:
            raise LibraryMissing()
        return row

    def remove_pilot_report(self, report_id):
        self.connection.execute(
            "DELETE FROM scientific.pilot_reports WHERE id=%s", (report_id,)
        )

    def pilot_audit(self, report_id, actor_id, action, correlation_id):
        self.connection.execute(
            """INSERT INTO public.audit_logs(actor_id,action,resource_type,resource_id,details)
            VALUES(%s,%s,'pilot_report',%s,%s)""",
            (
                actor_id,
                action,
                str(report_id),
                Jsonb({"correlation_id": str(correlation_id)}),
            ),
        )

    def list_pilot_reports(self, actor_id, limit, offset):
        return self.connection.execute(
            """SELECT p.id,p.organization_id,p.owner_id,p.visibility,p.title,p.estimate_id,p.created_at
            FROM scientific.pilot_reports p JOIN public.memberships m ON m.organization_id=p.organization_id
                AND m.user_id=%s AND m.status='active'
            JOIN public.organizations o ON o.id=m.organization_id AND o.status='active'
            WHERE p.visibility='organization' OR p.owner_id=%s
            ORDER BY p.created_at DESC,p.id LIMIT %s OFFSET %s""",
            (actor_id, actor_id, limit, offset),
        ).fetchall()
