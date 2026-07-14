"""
The only module allowed to query profiles/study_plans/study_sessions/
chat_messages. Every function takes an `auth` dict (the same shape as
st.session_state.auth: access_token, refresh_token, user_id, ...) and builds
its Supabase client via supabase_service.build_user_client, so every query
runs scoped to that specific user's session - Row Level Security then
enforces ownership server-side on top of that.

This module also owns the DB-row <-> in-memory-dict field mapping
(study_date<->date, id<->session_id) so nothing else needs to know the
DB's column names, and the "never report success on a failed write"
mechanism required by the agent tools: a Postgres UPDATE/DELETE whose WHERE
clause matches zero rows (wrong id, or RLS quietly filtering it out) comes
back as HTTP 200 with an empty data list - NOT an exception - so every
write function here explicitly checks the row count and raises DatabaseError
if the write didn't actually land, on top of catching real API errors.
"""

from datetime import date, datetime

from postgrest.exceptions import APIError

import supabase_service


class DatabaseError(Exception):
    """Raised for any failed or silently-no-op database write/read."""


class SchemaMissingError(DatabaseError):
    """
    Raised when PostgREST reports a required table missing from its schema
    cache (code PGRST205) - in practice this almost always means
    migrations/0001_init.sql was never run against this Supabase project
    (or was run against a different one than SUPABASE_URL now points at).
    """


# The exact PostgREST error code for "table not in schema cache". See
# https://postgrest.org/en/stable/references/errors.html#pgrst205
_SCHEMA_MISSING_CODE = "PGRST205"

MIGRATION_HINT = (
    "לא נמצאו טבלאות בסיס הנתונים הנדרשות של האפליקציה "
    "(public.profiles / study_plans / study_sessions / chat_messages). "
    "יש להריץ את הקובץ migrations/0001_init.sql בעורך ה-SQL של פרויקט "
    "Supabase (SUPABASE_URL הנוכחי), ולאחר מכן לרענן את האפליקציה."
)


def _client(auth: dict):
    return supabase_service.build_user_client(auth["access_token"], auth["refresh_token"])


def _run(auth: dict, fn):
    try:
        return fn(_client(auth))
    except APIError as error:
        if getattr(error, "code", None) == _SCHEMA_MISSING_CODE:
            raise SchemaMissingError(MIGRATION_HINT) from error
        raise DatabaseError(getattr(error, "message", None) or str(error)) from error
    except supabase_service.AuthError as error:
        raise DatabaseError(str(error)) from error


def ensure_schema_ready(auth: dict) -> None:
    """
    Cheap probe meant to be called once at the start of a login bootstrap,
    before loading any user data - raises SchemaMissingError immediately
    with a clear, actionable message instead of failing deep inside
    whichever table happens to get queried first.
    """

    def op(client):
        client.table("profiles").select("id").limit(1).execute()

    _run(auth, op)


def _require_rows(response, expected_min: int, action: str):
    if len(response.data) < expected_min:
        raise DatabaseError(f"{action} לא עודכן בשרת - ייתכן שהפריט לא נמצא.")
    return response.data


def _iso(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


# ---------------------------------------------------------------------------
# profiles
# ---------------------------------------------------------------------------

def create_profile(auth: dict, full_name: str | None, grade: str | None) -> dict:
    row = {"id": auth["user_id"], "full_name": full_name, "grade": grade}

    def op(client):
        # Upsert, not a plain insert: the on_auth_user_created DB trigger
        # (migrations/0001_init.sql) already created this row the moment
        # the auth user was created, so a plain insert would hit a
        # duplicate-key conflict here every single time.
        response = client.table("profiles").upsert(row, on_conflict="id").execute()
        return _require_rows(response, 1, "הפרופיל")[0]

    return _run(auth, op)


def load_profile(auth: dict) -> dict | None:
    def op(client):
        response = (
            client.table("profiles").select("*").eq("id", auth["user_id"]).limit(1).execute()
        )
        return response.data[0] if response.data else None

    return _run(auth, op)


# ---------------------------------------------------------------------------
# study_plans
# ---------------------------------------------------------------------------

def create_study_plan(
    auth: dict,
    subject: str,
    exam_date_value: date,
    daily_minutes: int,
    confidence: int,
    difficult_topics: list[str],
) -> dict:
    row = {
        "user_id": auth["user_id"],
        "subject": subject,
        "exam_date": _iso(exam_date_value),
        "daily_minutes": daily_minutes,
        "confidence": confidence,
        "difficult_topics": difficult_topics,
        "status": "active",
    }

    def op(client):
        response = client.table("study_plans").insert(row).execute()
        plan_row = _require_rows(response, 1, "תוכנית הלימוד")[0]
        plan_row["exam_date"] = date.fromisoformat(plan_row["exam_date"])
        return plan_row

    return _run(auth, op)


def load_active_study_plan(auth: dict) -> dict | None:
    def op(client):
        response = (
            client.table("study_plans")
            .select("*")
            .eq("user_id", auth["user_id"])
            .eq("status", "active")
            .limit(1)
            .execute()
        )
        if not response.data:
            return None
        plan_row = response.data[0]
        plan_row["exam_date"] = date.fromisoformat(plan_row["exam_date"])
        return plan_row

    return _run(auth, op)


def delete_study_plan(auth: dict, plan_id: str) -> None:
    def op(client):
        response = (
            client.table("study_plans")
            .delete()
            .eq("id", plan_id)
            .eq("user_id", auth["user_id"])
            .execute()
        )
        _require_rows(response, 1, "תוכנית הלימוד")

    _run(auth, op)


# ---------------------------------------------------------------------------
# study_sessions
# ---------------------------------------------------------------------------

def _session_to_row(session: dict, plan_id: str, user_id: str) -> dict:
    return {
        "id": session["session_id"],
        "plan_id": plan_id,
        "user_id": user_id,
        "study_date": _iso(session["date"]),
        "topic": session["topic"],
        "minutes": session["minutes"],
        "task": session["task"],
        "session_type": session["session_type"],
        "completed": session["completed"],
        "skipped": session["skipped"],
        "feedback": session.get("feedback"),
        "last_updated": _iso(session.get("last_updated")),
    }


def _row_to_session(row: dict) -> dict:
    last_updated = row.get("last_updated")
    return {
        "session_id": row["id"],
        "topic": row["topic"],
        "date": date.fromisoformat(row["study_date"]),
        "minutes": row["minutes"],
        "task": row["task"],
        "session_type": row["session_type"],
        "completed": row["completed"],
        "skipped": row["skipped"],
        "feedback": row.get("feedback"),
        "last_updated": datetime.fromisoformat(last_updated).date() if last_updated else None,
    }


def load_study_sessions(auth: dict, plan_id: str) -> list[dict]:
    def op(client):
        response = (
            client.table("study_sessions")
            .select("*")
            .eq("plan_id", plan_id)
            .order("study_date")
            .execute()
        )
        return [_row_to_session(row) for row in response.data]

    return _run(auth, op)


def save_study_sessions(auth: dict, plan_id: str, sessions: list[dict]) -> list[dict]:
    rows = [_session_to_row(session, plan_id, auth["user_id"]) for session in sessions]

    def op(client):
        response = client.table("study_sessions").insert(rows).execute()
        _require_rows(response, len(rows), "מפגשי הלמידה")
        return [_row_to_session(row) for row in response.data]

    return _run(auth, op)


def update_study_session(auth: dict, session_id: str, **fields) -> dict:
    payload = {key: _iso(value) for key, value in fields.items()}
    payload.setdefault("last_updated", _iso(datetime.now()))

    def op(client):
        response = (
            client.table("study_sessions")
            .update(payload)
            .eq("id", session_id)
            .eq("user_id", auth["user_id"])
            .execute()
        )
        row = _require_rows(response, 1, "המפגש")[0]
        return _row_to_session(row)

    return _run(auth, op)


def mark_session_completed(auth: dict, session_id: str, feedback: str | None = None) -> dict:
    fields = {"completed": True, "skipped": False}
    if feedback:
        fields["feedback"] = feedback
    return update_study_session(auth, session_id, **fields)


def mark_session_skipped(auth: dict, session_id: str, reason: str | None = None) -> dict:
    fields = {"completed": False, "skipped": True}
    if reason:
        fields["feedback"] = reason
    return update_study_session(auth, session_id, **fields)


# ---------------------------------------------------------------------------
# chat_messages
# ---------------------------------------------------------------------------

def save_chat_message(auth: dict, plan_id: str, role: str, content: str) -> dict:
    row = {
        "user_id": auth["user_id"],
        "plan_id": plan_id,
        "role": role,
        "content": content,
    }

    def op(client):
        response = client.table("chat_messages").insert(row).execute()
        return _require_rows(response, 1, "הודעת הצ'אט")[0]

    return _run(auth, op)


def load_chat_history(auth: dict, plan_id: str, limit: int | None = None) -> list[dict]:
    def op(client):
        query = (
            client.table("chat_messages")
            .select("role, content, created_at")
            .eq("plan_id", plan_id)
            .order("created_at")
        )
        if limit is not None:
            query = query.limit(limit)
        response = query.execute()
        return [{"role": row["role"], "content": row["content"]} for row in response.data]

    return _run(auth, op)
