from copy import deepcopy

from fastapi import FastAPI

from tools.check_contract import breaking_changes, route_collisions


def contract():
    return {
        "paths": {"/items": {"get": {"responses": {"200": {}}, "parameters": []}}},
        "components": {
            "schemas": {
                "Item": {
                    "type": "object",
                    "required": ["id"],
                    "properties": {"id": {"type": "string"}},
                }
            }
        },
    }


def test_contract_check_detects_removed_route_required_field_and_error_response():
    before = contract()
    after = deepcopy(before)
    del after["paths"]["/items"]
    assert any(
        "ruta eliminada" in message for message in breaking_changes(before, after)
    )
    after = deepcopy(before)
    del after["components"]["schemas"]["Item"]["properties"]["id"]
    assert any(
        "campos obligatorios eliminados" in message
        for message in breaking_changes(before, after)
    )
    after = deepcopy(before)
    after["paths"]["/items"]["get"]["responses"] = {"201": {}}
    assert any(
        "respuesta eliminada" in message for message in breaking_changes(before, after)
    )


def test_optional_field_is_compatible_but_new_required_parameter_is_not():
    before = contract()
    after = deepcopy(before)
    after["components"]["schemas"]["Item"]["properties"]["description"] = {
        "type": "string"
    }
    assert breaking_changes(before, after) == []
    after["paths"]["/items"]["get"]["parameters"] = [
        {"in": "query", "name": "required_id", "required": True}
    ]
    assert breaking_changes(before, after)


def test_route_collision_is_detected_before_openapi_hides_it():
    app = FastAPI()
    app.add_api_route("/same", lambda: None, methods=["GET"])
    app.add_api_route("/same", lambda: None, methods=["GET"])
    assert route_collisions(app) == ["GET /same"]


def test_library_examples_match_published_and_review_contracts():
    from app.library import VersionOutput, FORBIDDEN_EXAMPLE

    examples = VersionOutput.model_json_schema()["examples"]
    versions = [VersionOutput.model_validate(item) for item in examples]
    assert {version.status for version in versions} == {"published", "in_review"}
    assert FORBIDDEN_EXAMPLE["error"] == "forbidden"
    assert "correlation_id" in FORBIDDEN_EXAMPLE
