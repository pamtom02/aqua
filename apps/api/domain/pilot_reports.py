"""Immutable pilot report composition using server-resolved scientific evidence."""

import html
import re
from math import fsum, isfinite, sqrt

from domain.library import LibraryConflict

WARNING = "Clorofila-a experimental: no acredita toxicidad, agua segura ni pronóstico."


def reference_metrics(observed, predicted):
    if len(observed) != len(predicted) or not 2 <= len(observed) <= 2000:
        raise ValueError(
            "Se necesitan parejas acotadas para las métricas de referencia."
        )
    if any(not isfinite(value) for value in [*observed, *predicted]):
        raise ValueError("Las métricas requieren valores finitos.")
    errors = [actual - estimate for actual, estimate in zip(observed, predicted)]
    mean = fsum(observed) / len(observed)
    variance = fsum((actual - mean) ** 2 for actual in observed)
    return {
        "sample_count": len(observed),
        "mae": fsum(abs(error) for error in errors) / len(errors),
        "rmse": sqrt(fsum(error**2 for error in errors) / len(errors)),
        "r2": 1 - fsum(error**2 for error in errors) / variance if variance else None,
        "unit": "µg/L",
    }


def compose_report(
    report_id,
    estimate,
    resources,
    *,
    title,
    method,
    limitations,
    expected_dataset_version=None,
):
    prediction = estimate["prediction"]
    if (
        expected_dataset_version is not None
        and prediction.get("dataset_version") != expected_dataset_version
    ):
        raise LibraryConflict(
            "La estimación no pertenece a la versión de dataset solicitada."
        )
    references = {
        "result": {
            "id": str(prediction["id"]),
            "value": prediction["value"],
            "unit": prediction["unit"],
            "observed_at": prediction["observed_at"],
            "variable": prediction["variable"],
        },
        "scene": {
            "id": prediction.get("scene_id"),
            "acquired_at": prediction["observed_at"],
        },
        "dataset": {
            "id": prediction.get("dataset_id"),
            "version": prediction.get("dataset_version"),
        },
        "model": {
            "id": prediction.get("model_id"),
            "version": prediction.get("model_version"),
        },
        "processing": {"id": prediction.get("processing_version")},
        "job": {"id": str(estimate["job_id"]) if estimate.get("job_id") else None},
    }
    for kind, reference in references.items():
        reference["available"] = bool(reference.get("id"))
        reference["href"] = (
            f"/api/v1/reports/{report_id}/references/{kind}"
            if reference["available"]
            else None
        )
    warnings = list(prediction.get("warnings", [])) + [
        WARNING,
        "Incertidumbre calibrada no disponible; la dispersión entre redes no es un intervalo de confianza.",
    ]
    missing = [
        name for name, reference in references.items() if not reference["available"]
    ]
    if missing:
        warnings.append(
            "Referencias no informadas por el resultado: " + ", ".join(missing) + "."
        )
    return {
        "schema": "aquabloom-pilot-report-v1",
        "title": title,
        "method": method,
        "limitations": limitations,
        "content_format": "plain_text",
        "experimental": True,
        "warnings": warnings,
        "references": references,
        "resources": resources,
        "quality": prediction.get("quality"),
        "measurement": estimate.get("measurement"),
        "metrics": estimate.get("metrics"),
        "metrics_scope": estimate.get(
            "metrics_scope",
            "No se informan métricas de una evaluación nueva en este resultado.",
        ),
        "missing_references": missing,
    }


def markdown_text(value):
    # Escape raw HTML and Markdown constructs; data never becomes an image,
    # command, HTML node or arbitrary external hyperlink in an exported report.
    escaped = html.escape(str(value), quote=True)
    return re.sub(r"([\\`*_{}\[\]()#!|>])", r"\\\1", escaped)


def export_markdown(report, public_origin):
    data = report["payload"]
    result = data["references"]["result"]
    lines = [
        "# " + markdown_text(data["title"]),
        "",
        "## Método",
        markdown_text(data["method"]),
        "",
        "## Resultado",
        f"{result['value']} {markdown_text(result['unit'])}",
        "Adquisición: " + markdown_text(result["observed_at"]),
        "",
        "## Limitaciones",
        markdown_text(data["limitations"]),
        "",
        "## Advertencias",
    ]
    lines += ["- " + markdown_text(warning) for warning in data["warnings"]]
    lines += ["", "## Métricas de referencia", markdown_text(data["metrics_scope"])]
    if data["metrics"]:
        metrics = data["metrics"]
        lines += [
            f"n: {metrics['sample_count']}; MAE: {metrics['mae']:.6f} µg/L; RMSE: {metrics['rmse']:.6f} µg/L",
            "R²: "
            + (f"{metrics['r2']:.6f}" if metrics["r2"] is not None else "no definido"),
        ]
    else:
        lines.append("Métricas no disponibles.")
    lines += ["", "## Procedencia"]
    for name, reference in data["references"].items():
        if reference["available"]:
            # Relative hrefs are created from UUIDs by the server, never user text.
            lines.append(
                f"- {name}: [{markdown_text(reference['id'])}]({public_origin}{reference['href']})"
            )
            if reference.get("version"):
                lines.append("  Versión: " + markdown_text(reference["version"]))
        else:
            lines.append("- " + name + ": no informado.")
    lines += ["", "## Recursos de biblioteca"]
    for resource in data["resources"]:
        lines.append(
            f"- {markdown_text(resource['attribution'])}; SHA-256: {resource.get('checksum','no informado')}"
        )
    return "\n".join(lines) + "\n"
