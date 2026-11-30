"""Check route collisions and backwards compatibility of the published OpenAPI."""

import argparse
import json
from collections import Counter
from pathlib import Path


def route_collisions(app):
    pairs = Counter(
        (method, route.path)
        for route in app.routes
        for method in getattr(route, "methods", [])
        if method not in {"HEAD", "OPTIONS"}
    )
    return [f"{method} {path}" for (method, path), count in pairs.items() if count > 1]


def breaking_changes(previous, current):
    errors = []
    for path, methods in previous.get("paths", {}).items():
        for method, operation in methods.items():
            if method not in {
                "get",
                "post",
                "put",
                "patch",
                "delete",
                "head",
                "options",
            }:
                continue
            candidate = current.get("paths", {}).get(path, {}).get(method)
            label = method.upper() + " " + path
            if candidate is None:
                errors.append(label + ": ruta eliminada")
                continue
            for status in operation.get("responses", {}):
                if status not in candidate.get("responses", {}):
                    errors.append(label + ": respuesta eliminada " + status)
            old_parameters = {
                (p["in"], p["name"]): p
                for p in operation.get("parameters", [])
                if "$ref" not in p
            }
            for parameter in candidate.get("parameters", []):
                key = (parameter.get("in"), parameter.get("name"))
                if parameter.get("required") and (
                    key not in old_parameters or not old_parameters[key].get("required")
                ):
                    errors.append(
                        label + ": parámetro obligatorio nuevo " + str(key[1])
                    )
            if candidate.get("requestBody", {}).get("required") and not operation.get(
                "requestBody", {}
            ).get("required"):
                errors.append(label + ": cuerpo obligatorio nuevo")
    old_schemas = previous.get("components", {}).get("schemas", {})
    new_schemas = current.get("components", {}).get("schemas", {})
    for name, schema in old_schemas.items():
        candidate = new_schemas.get(name)
        if candidate is None:
            errors.append("Esquema eliminado: " + name)
            continue
        old_required = set(schema.get("required", []))
        removed = old_required - set(candidate.get("properties", {}))
        if removed:
            errors.append(
                name + ": campos obligatorios eliminados " + ", ".join(sorted(removed))
            )
        if schema.get("type") and candidate.get("type") != schema["type"]:
            errors.append(name + ": tipo cambiado")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path)
    parser.add_argument(
        "--baseline", type=Path, default=Path("contracts/openapi.before-sprint3.json")
    )
    args = parser.parse_args()
    from app.main import app

    candidate = app.openapi()
    errors = route_collisions(app)
    if args.baseline.exists():
        errors += breaking_changes(
            json.loads(args.baseline.read_text(encoding="utf8")), candidate
        )
    if errors:
        print(json.dumps({"status": "failed", "errors": errors}, ensure_ascii=False))
        raise SystemExit(1)
    if args.export:
        args.export.parent.mkdir(parents=True, exist_ok=True)
        args.export.write_text(
            json.dumps(candidate, ensure_ascii=False, indent=2) + "\n",
            encoding="utf8",
            newline="\n",
        )
    print(
        json.dumps(
            {
                "status": "passed",
                "paths": len(candidate["paths"]),
                "route_collisions": 0,
                "breaking_changes_detected": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
