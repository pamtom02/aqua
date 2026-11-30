import pytest

from domain.library import (
    LibraryConflict,
    LibraryError,
    LibraryForbidden,
    readable,
    require_draft,
    require_reviewer,
    validate_file,
    validate_source_url,
)
from domain.pilot_reports import compose_report, export_markdown
from domain.pilot_reports import reference_metrics


@pytest.mark.parametrize(
    "filename,content",
    [
        ("../private.md", b"text"),
        ("x.html", b"<h1>text</h1>"),
        ("x.pdf", b"%PDF"),
        ("x.md", b""),
        ("x.md", b"a" * (1048576 + 1)),
        ("x.md", b"\xff\x00"),
        ("x.txt", b"a\x00b"),
    ],
)
def test_file_allowlist_and_content_limits(filename, content):
    with pytest.raises(LibraryError):
        validate_file(filename, content)


def test_plain_text_keeps_bytes_checksum_and_never_executes_content():
    data = b"<script>alert(1)</script>\n```python\nimport os\n```"
    result = validate_file("reference.md", data)
    assert result["size"] == len(data)
    assert result["content_type"] == "text/plain; charset=utf-8"
    assert len(result["checksum"]) == 64


@pytest.mark.parametrize(
    "url",
    [
        "http://source.test",
        "https://user:secret@source.test",
        "file:///etc/passwd",
        "https://source.test/#private",
    ],
)
def test_provenance_rejects_non_https_and_credentials(url):
    with pytest.raises(LibraryError):
        validate_source_url(url)


def test_self_review_and_immutable_or_stale_versions_are_rejected():
    with pytest.raises(LibraryForbidden):
        require_reviewer("admin", "supervisor", "same-author", "same-author")
    with pytest.raises(LibraryForbidden):
        require_reviewer(None, "administrador", "reviewer", "author")
    with pytest.raises(LibraryConflict):
        require_draft({"status": "published", "revision": 2}, 2)
    with pytest.raises(LibraryConflict):
        require_draft({"status": "draft", "revision": 2}, 1)


def test_org_role_never_grants_visibility_in_a_foreign_organization():
    assert not readable(
        {"status": "in_review", "visibility": "private"},
        "owner",
        "outsider",
        None,
        "administrador",
    )
    assert not readable(
        {"status": "published", "visibility": "organization"},
        "owner",
        "outsider",
        None,
        "supervisor",
    )
    assert readable(
        {"status": "published", "visibility": "public"},
        "owner",
        "outsider",
        None,
        "auditor",
    )


def estimate():
    return {
        "prediction": {
            "id": "estimate-id",
            "value": 0,
            "unit": "µg/L",
            "observed_at": "2026-11-20T14:00:00Z",
            "variable": "chlorophyll-a",
            "scene_id": "sentinel-scene",
            "dataset_id": "dataset-id",
            "dataset_version": "dataset-v1",
            "model_id": "model-id",
            "model_version": "mlp-v1",
            "warnings": [],
        }
    }


def test_report_uses_canonical_evidence_and_rejects_wrong_dataset_version():
    with pytest.raises(LibraryConflict):
        compose_report(
            "report",
            estimate(),
            [],
            title="Pilot",
            method="MLP",
            limitations="Experimental",
            expected_dataset_version="wrong-v2",
        )
    report = compose_report(
        "report",
        estimate(),
        [],
        title="Pilot",
        method="MLP",
        limitations="Experimental",
    )
    assert report["references"]["result"]["value"] == 0
    assert report["references"]["scene"]["id"] == "sentinel-scene"
    assert report["missing_references"] == ["processing", "job"]
    assert any("Incertidumbre" in warning for warning in report["warnings"])


def test_markdown_export_escapes_active_html_and_arbitrary_links():
    payload = compose_report(
        "report",
        estimate(),
        [],
        title="<script>alert(1)</script>",
        method="![image](https://attacker.test)\n```js\nprocess.exit()\n```",
        limitations="<iframe>",
    )
    result = export_markdown({"payload": payload}, "https://api.example.test")
    assert "<script>" not in result and "<iframe>" not in result
    assert "![" not in result and "```" not in result
    assert "https://api.example.test/api/v1/reports/report/references/model" in result


def test_reference_metrics_preserve_zero_and_are_not_point_uncertainty():
    metrics = reference_metrics([0, 2], [0, 2])
    assert metrics["mae"] == 0 and metrics["rmse"] == 0 and metrics["r2"] == 1
    with pytest.raises(ValueError):
        reference_metrics([0, float("nan")], [0, 2])


@pytest.mark.parametrize("text", ["unsafe\x00title", "invalid\ud800text"])
def test_http_metadata_rejects_controls_and_invalid_unicode(text):
    from app.library_schemas import ResourceReportInput
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ResourceReportInput(reason=text)
