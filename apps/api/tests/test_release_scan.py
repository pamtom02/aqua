from tools.scan_public_artifacts import inspect, release_path


def test_release_scan_reports_rule_names_without_secret_contents():
    value = b"ghp_" + b"Z" * 36
    assert inspect(value) == ["github_token"]
    assert inspect(b"unrelated data", [b"private-value-12345"]) == []
    assert inspect(b"private-value-12345", [b"private-value-12345"]) == [
        "local_private_value"
    ]
    assert inspect(b"-----BEGIN RSA PRIVATE " + b"KEY-----") == ["private_key"]


def test_release_scope_excludes_personal_files_and_mobile():
    assert release_path("apps/api/app/main.py")
    assert not release_path(".env")
    assert not release_path("apps/mobile/.env")
