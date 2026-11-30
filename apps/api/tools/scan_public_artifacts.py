"""Scan release sources/ZIP for high-confidence secrets without printing values.

This is a release guard, not a replacement for provider-side secret scanning.
Optional local private files provide exact matches; they are never copied.
"""

import argparse
import json
from pathlib import Path
import re
import subprocess
import zipfile

PATTERNS = {
    "private_key": re.compile(
        rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE " + rb"KEY-----"
    ),
    "github_token": re.compile(
        rb"(?:gh[pousr]_" + rb"[A-Za-z0-9]{36,}|github_pat_" + rb"[A-Za-z0-9_]{60,})"
    ),
    "aws_access_key": re.compile(rb"(?:AKIA|ASIA)" + rb"[A-Z0-9]{16}"),
}
PRIVATE_FIELD = re.compile(r"password|secret|token|jwt|mfa|api.?key", re.I)
DIRECTORIES = (
    "apps/api/",
    "apps/satellite/",
    "apps/scientific/",
    "docs/",
    ".github/workflows/",
)
ROOT_FILES = {
    "README.md",
    ".env.example",
    "compose.yaml",
    ".gitignore",
    ".dockerignore",
}


def release_path(name):
    return name in ROOT_FILES or name.startswith(DIRECTORIES)


def secret_values(directory):
    values = set()

    def visit(value, key=""):
        if isinstance(value, dict):
            for child_key, child in value.items():
                visit(child, child_key)
        elif isinstance(value, list):
            for child in value:
                visit(child, key)
        elif isinstance(value, str) and PRIVATE_FIELD.search(key) and len(value) >= 16:
            values.add(value.encode("utf8"))

    if directory:
        for path in directory.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix == ".json":
                visit(json.loads(path.read_text(encoding="utf-8-sig")))
            elif path.suffix == ".env":
                for line in path.read_text(encoding="utf-8-sig").splitlines():
                    key, sep, value = line.partition("=")
                    if sep and not key.lstrip().startswith("#"):
                        visit(value.strip().strip("\"'"), key)
    return values


def inspect(data, private_values=()):
    matches = [name for name, pattern in PATTERNS.items() if pattern.search(data)]
    if any(value in data for value in private_values):
        matches.append("local_private_value")
    return matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path)
    parser.add_argument("--private-dir", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    private_values = secret_values(args.private_dir)
    failures, count = [], 0
    if args.zip:
        with zipfile.ZipFile(args.zip) as archive:
            for entry in archive.infolist():
                if not entry.is_dir():
                    count += 1
                    failures.extend(
                        {"path": entry.filename, "rule": rule}
                        for rule in inspect(archive.read(entry), private_values)
                    )
    else:
        names = (
            subprocess.check_output(
                ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                cwd=root,
            )
            .decode("utf8")
            .split("\0")
        )
        for name in sorted(set(names)):
            if release_path(name) and (root / name).is_file():
                count += 1
                failures.extend(
                    {"path": name, "rule": rule}
                    for rule in inspect((root / name).read_bytes(), private_values)
                )
    print(
        json.dumps(
            {
                "status": "failed" if failures else "passed",
                "files": count,
                "local_private_comparison": bool(private_values),
                "findings": failures,
            }
        )
    )
    raise SystemExit(bool(failures))


if __name__ == "__main__":
    main()
