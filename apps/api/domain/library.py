"""Library trust rules, independent of HTTP, SQL and file storage."""

import hashlib
import re
from urllib.parse import urlsplit


class LibraryError(ValueError):
    status = 400
    code = "invalid_request"

    def __init__(self, message="Solicitud de biblioteca inválida."):
        super().__init__(message)


class LibraryMissing(LibraryError):
    status, code = 404, "not_found"

    def __init__(self):
        super().__init__("Recurso no disponible.")


class LibraryForbidden(LibraryError):
    status, code = 403, "forbidden"

    def __init__(self):
        super().__init__("No tienes permiso para esta operación.")


class LibraryConflict(LibraryError):
    status, code = 409, "version_conflict"


WRITER_ROLES = {"administrador", "admin", "investigador", "supervisor"}


def require_author(member_role, user_role):
    if member_role not in {"admin", "member"} or user_role not in WRITER_ROLES:
        raise LibraryForbidden()


def require_reviewer(member_role, user_role, actor_id, author_id):
    if not member_role or not (
        member_role == "admin" or user_role in {"supervisor", "administrador", "admin"}
    ):
        raise LibraryForbidden()
    if str(actor_id) == str(author_id):
        raise LibraryForbidden()


def require_publisher(member_role):
    if member_role != "admin":
        raise LibraryForbidden()


def readable(version, owner_id, actor_id, member_role, user_role):
    if str(owner_id) == str(actor_id) and member_role:
        return True
    if version["status"] == "published":
        return version["visibility"] == "public" or (
            version["visibility"] == "organization" and bool(member_role)
        )
    return bool(member_role) and (
        member_role == "admin" or user_role in {"supervisor", "administrador", "admin"}
    )


def require_draft(version, expected_revision):
    if version["status"] not in {"draft", "rejected"}:
        raise LibraryConflict(
            "Solo se puede editar un borrador; una publicación es inmutable."
        )
    if version["revision"] != expected_revision:
        raise LibraryConflict("La versión cambió. Actualiza la ficha antes de editar.")


def validate_source_url(value):
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.port not in {None, 443}
        ):
            raise ValueError("Invalid source")
    except (ValueError, TypeError):
        raise LibraryError(
            "La procedencia debe ser una URL HTTPS sin credenciales, consulta ni fragmentos."
        ) from None
    return value


def validate_file(filename, content):
    # The pilot intentionally accepts plain UTF-8 documents only. No executable
    # documents, HTML rendering, XML parsers, archives or office macros.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,75}\.(?:md|txt)", filename):
        raise LibraryError("Solo se admiten documentos .md o .txt con nombre simple.")
    if not 1 <= len(content) <= 1048576:
        raise LibraryError("El documento debe tener entre un byte y 1 MiB.")
    try:
        text = content.decode("utf-8")
        if "\x00" in text or any(
            ord(char) < 32 and char not in "\n\r\t" for char in text
        ):
            raise ValueError("Control character")
    except (UnicodeError, ValueError):
        raise LibraryError("El documento debe ser texto UTF-8 válido.") from None
    return {
        "filename": filename,
        "content_type": "text/plain; charset=utf-8",
        "size": len(content),
        "checksum": hashlib.sha256(content).hexdigest(),
    }
