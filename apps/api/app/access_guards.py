"""HTTP composition for bounded authenticated operations and recent MFA."""

from datetime import datetime, timezone, timedelta
from uuid import UUID

from fastapi import HTTPException

from app.database import database
from infrastructure.access_limits import consume_budget, session_step_up


def request_budget(request, user_id, scope):
    if database is None:
        raise HTTPException(503, "Base de datos sin configurar.")
    peer = request.client.host if request.client else "unknown"
    if not consume_budget(database, scope, user_id, peer):
        raise HTTPException(
            429,
            "Demasiadas solicitudes; vuelve a intentarlo más tarde.",
            headers={"Retry-After": "900"},
        )


def require_recent_mfa(user):
    session = session_step_up(database, UUID(user["sid"]), UUID(user["sub"]))
    if not session or not session["mfa_verified"]:
        raise HTTPException(
            403, "Confirma el segundo factor antes de esta operación sensible."
        )
    if session["created_at"] < datetime.now(timezone.utc) - timedelta(minutes=5):
        raise HTTPException(
            401, "Inicia sesión nuevamente para esta operación sensible."
        )
