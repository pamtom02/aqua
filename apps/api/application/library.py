"""Library operations and authorization; persistence is an injected boundary."""

import hashlib

from domain.library import (
    LibraryConflict,
    LibraryError,
    LibraryForbidden,
    LibraryMissing,
    readable,
    require_author,
    require_draft,
    require_publisher,
    require_reviewer,
    validate_file,
)


class LibraryService:
    def __init__(self, store):
        self.store = store

    def _context(self, tx, resource_id, version_id, actor, *, edit=False):
        resource = tx.resource(resource_id)
        role = tx.member_role(resource["organization_id"], actor["id"])
        version = tx.version(resource_id, version_id or resource["selected_version_id"])
        if edit:
            require_author(role, actor["role"])
            if str(resource["owner_id"]) != str(actor["id"]):
                raise LibraryForbidden()
        elif not readable(
            version, resource["owner_id"], actor["id"], role, actor["role"]
        ):
            raise LibraryMissing()
        return resource, version, role

    def _view(self, tx, resource, version, actor=None, role=None):
        selected_id = resource["selected_version_id"]
        published_id = resource["published_version_id"]
        if actor:
            if not readable(
                tx.version(version["resource_id"], selected_id),
                resource["owner_id"],
                actor["id"],
                role,
                actor["role"],
            ):
                selected_id = version["id"]
            if published_id and not readable(
                tx.version(version["resource_id"], published_id),
                resource["owner_id"],
                actor["id"],
                role,
                actor["role"],
            ):
                published_id = None
        return {
            **version,
            "organization_id": resource["organization_id"],
            "owner_id": resource["owner_id"],
            "selected_version_id": selected_id,
            "published_version_id": published_id,
            "is_official_dataset": False,
            "file": tx.file(version["id"]),
            "attribution": f"{version['author'] or 'Autor desconocido'}; {version['license']}; versión {version['number']}; {version['source_url']}",
        }

    def create(self, actor, data, correlation_id):
        with self.store.transaction(write=True) as tx:
            organization_id = data["organization_id"]
            require_author(tx.member_role(organization_id, actor["id"]), actor["role"])
            if not tx.lake_exists(data["lake_id"]):
                raise LibraryError("El lago no está disponible.")
            if tx.resource_count(organization_id) >= 500:
                raise LibraryConflict(
                    "La organización alcanzó el límite de quinientos recursos."
                )
            resource = tx.create_resource(organization_id, actor["id"])
            version = tx.create_version(resource, actor["id"], data)
            resource["selected_version_id"] = version["id"]
            tx.audit(resource, version, actor["id"], "resource_created", correlation_id)
            return self._view(tx, resource, version)

    def new_version(self, actor, resource_id, data, correlation_id):
        with self.store.transaction(write=True) as tx:
            resource, _, _ = self._context(tx, resource_id, None, actor, edit=True)
            if not tx.lake_exists(data["lake_id"]):
                raise LibraryError("El lago no está disponible.")
            if len(tx.versions(resource_id)) >= 100:
                raise LibraryConflict("El recurso alcanzó el límite de cien versiones.")
            version = tx.create_version(resource, actor["id"], data)
            resource["selected_version_id"] = version["id"]
            tx.audit(resource, version, actor["id"], "version_created", correlation_id)
            return self._view(tx, resource, version)

    def detail(self, actor, resource_id, version_id=None):
        with self.store.transaction() as tx:
            resource = tx.resource(resource_id)
            if version_id is None:
                role = tx.member_role(resource["organization_id"], actor["id"])
                selected = tx.version(resource_id, resource["selected_version_id"])
                if readable(
                    selected, resource["owner_id"], actor["id"], role, actor["role"]
                ):
                    version_id = selected["id"]
                else:
                    version_id = resource["published_version_id"]
            resource, version, role = self._context(tx, resource_id, version_id, actor)
            return self._view(tx, resource, version, actor, role)

    def list(self, actor, *, lake_id=None, limit=20, offset=0):
        with self.store.transaction() as tx:
            rows = tx.list_resources(actor["id"], actor["role"], lake_id, limit, offset)
            return {
                "items": [
                    self._view(
                        tx,
                        {
                            "owner_id": row["owner_id"],
                            "organization_id": row["organization_id"],
                            "selected_version_id": row["selected_version_id"],
                            "published_version_id": row["published_version_id"],
                        },
                        row,
                        actor,
                        tx.member_role(row["organization_id"], actor["id"]),
                    )
                    for row in rows
                ],
                "total": rows[0]["total"] if rows else 0,
                "limit": limit,
                "offset": offset,
            }

    def versions(self, actor, resource_id):
        with self.store.transaction() as tx:
            resource = tx.resource(resource_id)
            role = tx.member_role(resource["organization_id"], actor["id"])
            rows = [
                self._view(tx, resource, v, actor, role)
                for v in tx.versions(resource_id)
                if readable(v, resource["owner_id"], actor["id"], role, actor["role"])
            ]
            if not rows:
                raise LibraryMissing()
            return {"items": rows}

    def edit(self, actor, resource_id, version_id, data, correlation_id):
        with self.store.transaction(write=True) as tx:
            resource, version, _ = self._context(
                tx, resource_id, version_id, actor, edit=True
            )
            require_draft(version, data["expected_revision"])
            if not tx.lake_exists(data["lake_id"]):
                raise LibraryError("El lago no está disponible.")
            updated = tx.edit_version(version, data)
            tx.audit(resource, updated, actor["id"], "draft_edited", correlation_id)
            return self._view(tx, resource, updated)

    def check_file_edit(self, actor, resource_id, version_id, revision):
        with self.store.transaction() as tx:
            _, version, _ = self._context(tx, resource_id, version_id, actor, edit=True)
            require_draft(version, revision)

    def upload(
        self,
        actor,
        resource_id,
        version_id,
        revision,
        filename,
        content,
        correlation_id,
    ):
        with self.store.transaction(write=True) as tx:
            resource, version, _ = self._context(
                tx, resource_id, version_id, actor, edit=True
            )
            require_draft(version, revision)
            metadata = validate_file(filename, content)
            usage = tx.storage_usage(resource["organization_id"])
            previous = tx.file(version_id)
            extra = metadata["size"] - (previous["size"] if previous else 0)
            if (
                usage["organization"] + extra > 100 * 1024**2
                or usage["total"] + extra > 1024**3
            ):
                raise LibraryConflict(
                    "Se alcanzó la cuota de almacenamiento de biblioteca."
                )
            updated = tx.save_file(version_id, metadata, content)
            tx.audit(resource, updated, actor["id"], "file_uploaded", correlation_id)
            return self._view(tx, resource, updated)

    def download(self, actor, resource_id, version_id):
        with self.store.transaction() as tx:
            self._context(tx, resource_id, version_id, actor)
            file = tx.file(version_id, include_content=True)
            if not file:
                raise LibraryMissing()
            if hashlib.sha256(bytes(file["content"])).hexdigest() != file["checksum"]:
                raise LibraryConflict(
                    "La integridad del archivo no coincide; descarga suspendida."
                )
            return file

    def remove_file(self, actor, resource_id, version_id, revision, correlation_id):
        with self.store.transaction(write=True) as tx:
            resource, version, _ = self._context(
                tx, resource_id, version_id, actor, edit=True
            )
            require_draft(version, revision)
            tx.remove_file(version_id)
            tx.audit(
                resource, version, actor["id"], "draft_file_removed", correlation_id
            )

    def request_review(self, actor, resource_id, version_id, revision, correlation_id):
        with self.store.transaction(write=True) as tx:
            resource, version, _ = self._context(
                tx, resource_id, version_id, actor, edit=True
            )
            require_draft(version, revision)
            if not tx.file(version_id):
                raise LibraryConflict(
                    "Adjunta un documento antes de solicitar revisión."
                )
            result = tx.create_review(version, actor["id"])
            tx.audit(resource, version, actor["id"], "review_requested", correlation_id)
            return result

    def decide(self, actor, review_id, data, correlation_id):
        with self.store.transaction(write=True) as tx:
            review = tx.review(review_id)
            resource, version, role = self._context(
                tx, review["resource_id"], review["version_id"], actor
            )
            require_reviewer(role, actor["role"], actor["id"], review["requested_by"])
            if (
                review["status"] != "pending"
                or version["status"] != "in_review"
                or review["version_revision"] != version["revision"]
                or data["expected_revision"] != version["revision"]
            ):
                raise LibraryConflict(
                    "La solicitud de revisión está obsoleta o ya fue resuelta."
                )
            result = tx.decide_review(
                review, actor["id"], data["decision"], data["reason"]
            )
            tx.audit(
                resource,
                version,
                actor["id"],
                "review_" + data["decision"],
                correlation_id,
            )
            return result

    def withdraw(self, actor, resource_id, version_id, revision, correlation_id):
        with self.store.transaction(write=True) as tx:
            resource, version, _ = self._context(
                tx, resource_id, version_id, actor, edit=True
            )
            if version["status"] != "in_review" or version["revision"] != revision:
                raise LibraryConflict(
                    "La versión no tiene una revisión pendiente concordante."
                )
            updated = tx.withdraw(version_id)
            tx.audit(resource, version, actor["id"], "review_withdrawn", correlation_id)
            return self._view(tx, resource, updated)

    def publish(self, actor, resource_id, version_id, data, correlation_id):
        with self.store.transaction(write=True) as tx:
            resource, version, role = self._context(tx, resource_id, version_id, actor)
            require_publisher(role)
            if (
                version["status"] != "approved"
                or version["revision"] != data["expected_revision"]
                or str(resource["selected_version_id"])
                != str(data["expected_selected_version_id"])
                or str(version_id) != str(resource["selected_version_id"])
            ):
                raise LibraryConflict(
                    "Solo se publica la versión seleccionada, aprobada y vigente."
                )
            updated = tx.publish(resource, version, actor["id"])
            resource["published_version_id"] = version_id
            tx.audit(
                resource, version, actor["id"], "version_published", correlation_id
            )
            return self._view(tx, resource, updated)

    def reviews(self, actor, resource_id, version_id):
        with self.store.transaction() as tx:
            resource, _, role = self._context(tx, resource_id, version_id, actor)
            if not role or (
                str(resource["owner_id"]) != str(actor["id"])
                and role != "admin"
                and actor["role"] not in {"supervisor", "administrador", "admin"}
            ):
                raise LibraryForbidden()
            return {"items": tx.reviews(version_id)}

    def audit(self, actor, resource_id):
        with self.store.transaction() as tx:
            resource = tx.resource(resource_id)
            require_publisher(tx.member_role(resource["organization_id"], actor["id"]))
            return {"items": tx.audit_entries(resource_id)}

    def report_resource(self, actor, resource_id, version_id, reason, correlation_id):
        with self.store.transaction(write=True) as tx:
            resource, version, _ = self._context(tx, resource_id, version_id, actor)
            if version["status"] != "published":
                raise LibraryConflict("Solo se reportan publicaciones visibles.")
            result = tx.create_resource_report(version_id, actor["id"], reason)
            tx.audit(
                resource, version, actor["id"], "resource_reported", correlation_id
            )
            return result

    def resolve_report(self, actor, report_id, reason, correlation_id):
        with self.store.transaction(write=True) as tx:
            report = tx.resource_report(report_id)
            resource, version, role = self._context(
                tx, report["resource_id"], report["version_id"], actor
            )
            require_publisher(role)
            if report["status"] != "open":
                raise LibraryConflict("El reporte ya fue resuelto.")
            result = tx.resolve_resource_report(report_id, actor["id"], reason)
            tx.audit(
                resource,
                version,
                actor["id"],
                "resource_report_resolved",
                correlation_id,
            )
            return result

    def reports(self, actor, resource_id):
        with self.store.transaction() as tx:
            resource = tx.resource(resource_id)
            require_publisher(tx.member_role(resource["organization_id"], actor["id"]))
            return {"items": tx.list_resource_reports(resource_id)}
