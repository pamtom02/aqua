"""Dump/restore only an explicitly enabled disposable database; never production.

The archive stays in memory. Passwords must be in PGPASSWORD or a private service
file, never in subprocess arguments. No source/target databases are dropped.
"""

import json
import os
import re
import subprocess
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row


def snapshot(connection):
    result = {}
    queries = {
        "lakes": "SELECT id,name,geom FROM public.lakes ORDER BY id",
        "stations": "SELECT id,lake_id,code,point FROM public.stations ORDER BY id",
        "library_versions": "SELECT id,resource_id,number,status,title,license,source_url FROM library.versions ORDER BY id",
        "library_files": "SELECT version_id,checksum,size,content FROM library.files ORDER BY version_id",
        "pilot_reports": "SELECT id,estimate_id,payload FROM scientific.pilot_reports ORDER BY id",
        "dataset_versions": "SELECT id,dataset_id,version_number,status FROM dataset.versions ORDER BY id",
    }
    for name, query in queries.items():
        result[name] = connection.execute(query).fetchall()
    return result


def verify_recovery():
    dsn = os.environ.get("TEST_DATABASE_URL", "")
    if os.environ.get("AQUABLOOM_DISPOSABLE_TESTS") != "1" or not dsn:
        raise RuntimeError(
            "La restauración exige AQUABLOOM_DISPOSABLE_TESTS=1 y TEST_DATABASE_URL de ensayo."
        )
    if conninfo_to_dict(dsn).get("password"):
        raise RuntimeError(
            "Usa un servicio privado o PGPASSWORD; no se admiten claves dentro del DSN de herramientas."
        )
    with psycopg.connect(dsn, row_factory=dict_row) as source:
        name, user = source.info.dbname, source.info.user
        if not re.fullmatch(
            r"(?:aquabloom_test|(?:api|library|satellite)_tests_[a-f0-9]{12})", name
        ):
            raise RuntimeError("La base origen no tiene un nombre de ensayo permitido.")
        if (
            source.execute(
                "SELECT pg_database_size(current_database()) AS n"
            ).fetchone()["n"]
            > 100 * 1024**2
        ):
            raise RuntimeError("La base de ensayo supera el límite de 100 MiB.")
        before = snapshot(source)
        if not before["library_files"] or not before["pilot_reports"]:
            raise RuntimeError(
                "La restauración requiere un documento y un informe de ensayo, no tablas vacías."
            )
    target = "api_restore_" + uuid4().hex[:12]
    with psycopg.connect(dsn, dbname="postgres", autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))
    container = os.environ.get("TEST_POSTGRES_CONTAINER")
    directory = os.environ.get("TEST_POSTGRES_BIN")
    if container and not re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", container):
        raise RuntimeError("Identificador de contenedor de ensayo inválido.")

    def command(binary, database):
        if container:
            return [
                "docker",
                "exec",
                "--interactive",
                "--env",
                "PGPASSWORD",
                container,
                binary,
                "--host=127.0.0.1",
                "--username=" + user,
                "--dbname=" + database,
            ]
        executable = (
            str(Path(directory) / (binary + ".exe" if os.name == "nt" else binary))
            if directory
            else binary
        )
        return [executable, "--dbname=" + make_conninfo(dsn, dbname=database)]

    dumped = subprocess.run(
        command("pg_dump", name)
        + [
            "--format=custom",
            "--no-owner",
            "--no-acl",
            "--exclude-table-data=public.auth_sessions",
            "--exclude-table-data=public.login_attempts",
            "--exclude-table-data=public.user_mfa",
            "--exclude-table-data=public.mfa_recovery_codes",
        ],
        capture_output=True,
        timeout=90,
    )
    if dumped.returncode or len(dumped.stdout) > 100 * 1024**2:
        raise RuntimeError(
            "Falló el respaldo de ensayo; se suprimió el diagnóstico para no revelar conexión o datos."
        )
    restored = subprocess.run(
        command("pg_restore", target) + ["--exit-on-error", "--no-owner", "--no-acl"],
        input=dumped.stdout,
        capture_output=True,
        timeout=90,
    )
    if restored.returncode:
        raise RuntimeError(
            "Falló la restauración aislada; el origen permanece intacto."
        )
    with psycopg.connect(dsn, dbname=target, row_factory=dict_row) as connection:
        after = snapshot(connection)
        if before != after:
            raise RuntimeError(
                "El catálogo, documento o referencias restaurados no coinciden."
            )
        for table in ["auth_sessions", "user_mfa", "mfa_recovery_codes"]:
            if connection.execute(
                sql.SQL("SELECT count(*) AS n FROM public.{}").format(
                    sql.Identifier(table)
                )
            ).fetchone()["n"]:
                raise RuntimeError(
                    "La base restaurada conserva credenciales de sesión o segundo factor."
                )
    with psycopg.connect(dsn, row_factory=dict_row) as connection:
        if snapshot(connection) != before:
            raise RuntimeError(
                "El origen cambió durante la verificación de recuperación."
            )
    return {
        "status": "passed",
        "source_preserved": True,
        "archive_persisted": False,
        "restored_sessions": 0,
        "restored_mfa_credentials": 0,
        "record_counts": {name: len(rows) for name, rows in before.items()},
    }


if __name__ == "__main__":
    print(json.dumps(verify_recovery(), ensure_ascii=False))
