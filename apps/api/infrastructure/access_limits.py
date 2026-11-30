"""Persistent request windows and session step-up reads; no HTTP dependencies."""

import hashlib


def consume_budget(database, scope, user_id, peer):
    exceeded = False
    with database.connection() as connection:
        connection.execute(
            "DELETE FROM public.login_attempts WHERE window_start<now()-interval '1 day'"
        )
        for label, limit in [
            (f"{scope}:account:{user_id}", 60),
            (f"{scope}:peer:{peer}", 180),
        ]:
            key = hashlib.sha256(label.encode()).hexdigest()
            row = connection.execute(
                """INSERT INTO public.login_attempts(key,attempts,window_start)
                VALUES(%s,1,now()) ON CONFLICT(key) DO UPDATE SET
                attempts=CASE WHEN login_attempts.window_start<now()-interval '15 minutes' THEN 1 ELSE login_attempts.attempts+1 END,
                window_start=CASE WHEN login_attempts.window_start<now()-interval '15 minutes' THEN now() ELSE login_attempts.window_start END
                RETURNING attempts""",
                (key,),
            ).fetchone()
            exceeded |= row["attempts"] > limit
    return not exceeded


def session_step_up(database, session_id, user_id):
    with database.connection() as connection:
        return connection.execute(
            """SELECT mfa_verified,created_at FROM public.auth_sessions
            WHERE id=%s AND user_id=%s""",
            (session_id, user_id),
        ).fetchone()
