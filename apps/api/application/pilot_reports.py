"""Persist and retrieve authorized pilot reports through the library boundary."""

from uuid import uuid4

from domain.library import (
    LibraryConflict,
    LibraryForbidden,
    LibraryMissing,
    readable,
    require_author,
)
from domain.pilot_reports import compose_report, export_markdown


class PilotReportService:
    def __init__(self, store):
        self.store = store

    def create(self, actor, data, correlation_id):
        with self.store.transaction(write=True) as tx:
            role = tx.member_role(data["organization_id"], actor["id"])
            require_author(role, actor["role"])
            if tx.pilot_report_count(data["organization_id"]) >= 500:
                raise LibraryConflict(
                    "La organización alcanzó el límite de quinientos informes."
                )
            estimate = tx.estimate(data["estimate_id"])
            if not estimate:
                raise LibraryMissing()
            resources = []
            for version_id in data["resource_version_ids"]:
                resource = tx.resource_for_version(version_id)
                version = tx.version(resource["id"], version_id)
                member = tx.member_role(resource["organization_id"], actor["id"])
                if not readable(
                    version, resource["owner_id"], actor["id"], member, actor["role"]
                ):
                    raise LibraryMissing()
                if version["status"] != "published":
                    raise LibraryConflict(
                        "El informe solo puede citar versiones publicadas."
                    )
                if data["visibility"] == "organization" and (
                    version["visibility"] == "private"
                    or (
                        version["visibility"] == "organization"
                        and str(resource["organization_id"])
                        != str(data["organization_id"])
                    )
                ):
                    raise LibraryForbidden()
                file = tx.file(version_id)
                resources.append(
                    {
                        "id": str(version_id),
                        "resource_id": str(resource["id"]),
                        "version": version["number"],
                        "license": version["license"],
                        "source_url": version["source_url"],
                        "attribution": f"{version['author'] or 'Autor desconocido'}; {version['license']}; versión {version['number']}; {version['source_url']}",
                        "checksum": file["checksum"] if file else None,
                        "href": f"/api/v1/library/resources/{resource['id']}/versions/{version_id}/file",
                    }
                )
            report_id = uuid4()
            payload = compose_report(
                report_id,
                estimate,
                resources,
                title=data["title"],
                method=data["method"],
                limitations=data["limitations"],
                expected_dataset_version=data.get("expected_dataset_version"),
            )
            result = tx.create_pilot_report(report_id, actor["id"], data, payload)
            tx.pilot_audit(
                report_id, actor["id"], "pilot_report_created", correlation_id
            )
            return result

    def _report(self, tx, actor, report_id):
        report = tx.pilot_report(report_id)
        role = tx.member_role(report["organization_id"], actor["id"])
        if not role or (
            report["visibility"] == "private"
            and str(report["owner_id"]) != str(actor["id"])
        ):
            raise LibraryMissing()
        return report

    def detail(self, actor, report_id):
        with self.store.transaction() as tx:
            return self._report(tx, actor, report_id)

    def remove(self, actor, report_id, correlation_id):
        with self.store.transaction(write=True) as tx:
            report = self._report(tx, actor, report_id)
            if str(report["owner_id"]) != str(actor["id"]):
                raise LibraryForbidden()
            tx.remove_pilot_report(report_id)
            tx.pilot_audit(
                report_id, actor["id"], "pilot_report_deleted", correlation_id
            )

    def list(self, actor, limit, offset):
        with self.store.transaction() as tx:
            return {
                "items": tx.list_pilot_reports(actor["id"], limit, offset),
                "limit": limit,
                "offset": offset,
            }

    def export(self, actor, report_id, public_origin):
        return export_markdown(self.detail(actor, report_id), public_origin)

    def references(self, actor, report_id):
        report = self.detail(actor, report_id)
        return {
            "report_id": str(report["id"]),
            "estimate_id": str(report["estimate_id"]),
            "references": report["payload"]["references"],
            "resources": report["payload"]["resources"],
            "missing_references": report["payload"]["missing_references"],
        }

    def reference(self, actor, report_id, kind):
        reference = self.references(actor, report_id)["references"].get(kind)
        if not reference or not reference["available"]:
            raise LibraryMissing()
        return reference
