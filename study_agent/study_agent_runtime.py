"""
The decision-making layer of the Study Agent.

This module owns the agent's tools (functions that read or mutate the
study plan) and the multi-turn loop that lets Claude decide whether a
student's message requires calling one or more of those tools before
answering. Nothing here talks to Streamlit - it operates on a plain
plan_state dict, so it can be tested and reused independently of the UI.
"""

import json
import uuid
from datetime import date, timedelta

import agent_service
import database_service
from study_agent import MIN_SESSION_MINUTES, build_task_instruction

MAX_TOOL_ROUNDS = 5

# How many recent chat_messages get sent to Claude per turn - the DB and the
# on-screen chat_display keep the complete history regardless.
MAX_CHAT_HISTORY_FOR_CLAUDE = 20


def create_plan_state(
    exam_date: date,
    daily_minutes: int,
    sessions: list[dict],
    persistence: dict | None = None,
) -> dict:
    """
    Wraps the flat session list from build_study_plan with the extra
    context the agent's tools need (exam_date as the scheduling boundary,
    daily_minutes as the load budget) - this dict is the agent's entire
    working memory of the plan.

    persistence carries the STABLE identity needed to write through to the
    database ({"enabled": bool, "user_id": ..., "plan_id": ...}) - it
    deliberately never holds auth tokens, since those are refreshed
    per-login and passed into run_agent_turn/tools per call instead.
    Defaults to disabled, so every call site that doesn't know about
    Supabase (local dev mode, existing tests) keeps working unchanged.
    """

    return {
        "exam_date": exam_date,
        "daily_minutes": daily_minutes,
        "sessions": sessions,
        "persistence": persistence or {"enabled": False, "user_id": None, "plan_id": None},
    }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _find_session(plan_state: dict, session_id: int) -> dict | None:
    for session in plan_state["sessions"]:
        if session["session_id"] == session_id:
            return session
    return None


def _minutes_scheduled_on(plan_state: dict, target_date: date, exclude_session_id=None) -> int:
    return sum(
        s["minutes"]
        for s in plan_state["sessions"]
        if s["date"] == target_date and s["session_id"] != exclude_session_id
    )


def _pick_least_loaded_date(plan_state: dict, earliest: date, latest: date, exclude_session_id=None):
    """
    Picks the day with the fewest minutes already scheduled between
    earliest and latest (inclusive) - the mechanism behind "avoid
    overloading a single day" whenever the agent reschedules or adds work
    without an explicit date.
    """

    if earliest > latest:
        return None

    best_date, best_load = None, None
    current = earliest

    while current <= latest:
        load = _minutes_scheduled_on(plan_state, current, exclude_session_id)
        if best_load is None or load < best_load:
            best_date, best_load = current, load
        current += timedelta(days=1)

    return best_date


def _scheduling_window(plan_state: dict) -> tuple[date, date]:
    return date.today(), plan_state["exam_date"] - timedelta(days=1)


# ---------------------------------------------------------------------------
# Tools - each takes plan_state plus its own params, mutates plan_state in
# place when relevant, and returns a small JSON-serializable result dict
# with a "success" flag and a human-readable "message" Claude can relay.
# ---------------------------------------------------------------------------

def mark_session_completed(
    plan_state: dict, session_id, feedback: str | None = None, *, auth: dict | None = None
) -> dict:
    session = _find_session(plan_state, session_id)
    if session is None:
        return {"success": False, "message": f"לא נמצא מפגש עם מזהה {session_id}."}

    if plan_state["persistence"]["enabled"]:
        try:
            db_row = database_service.mark_session_completed(auth, session_id, feedback)
        except database_service.DatabaseError as error:
            return {"success": False, "message": f"עדכון בשרת נכשל: {error}"}
        last_updated = db_row["last_updated"]
    else:
        last_updated = date.today()

    session["completed"] = True
    session["skipped"] = False
    if feedback:
        session["feedback"] = feedback
    session["last_updated"] = last_updated

    return {
        "success": True,
        "message": f"המפגש '{session['topic']}' סומן כהושלם.",
        "session_id": session_id,
    }


def mark_session_skipped(
    plan_state: dict, session_id, reason: str | None = None, *, auth: dict | None = None
) -> dict:
    session = _find_session(plan_state, session_id)
    if session is None:
        return {"success": False, "message": f"לא נמצא מפגש עם מזהה {session_id}."}

    if plan_state["persistence"]["enabled"]:
        try:
            db_row = database_service.mark_session_skipped(auth, session_id, reason)
        except database_service.DatabaseError as error:
            return {"success": False, "message": f"עדכון בשרת נכשל: {error}"}
        last_updated = db_row["last_updated"]
    else:
        last_updated = date.today()

    session["completed"] = False
    session["skipped"] = True
    if reason:
        session["feedback"] = reason
    session["last_updated"] = last_updated

    return {
        "success": True,
        "message": f"המפגש '{session['topic']}' סומן כלא בוצע.",
        "session_id": session_id,
    }


def update_session_feedback(
    plan_state: dict, session_id, feedback: str, *, auth: dict | None = None
) -> dict:
    session = _find_session(plan_state, session_id)
    if session is None:
        return {"success": False, "message": f"לא נמצא מפגש עם מזהה {session_id}."}

    if plan_state["persistence"]["enabled"]:
        try:
            db_row = database_service.update_study_session(auth, session_id, feedback=feedback)
        except database_service.DatabaseError as error:
            return {"success": False, "message": f"עדכון בשרת נכשל: {error}"}
        last_updated = db_row["last_updated"]
    else:
        last_updated = date.today()

    session["feedback"] = feedback
    session["last_updated"] = last_updated

    return {"success": True, "message": "המשוב נשמר.", "session_id": session_id}


def reschedule_session(
    plan_state: dict,
    session_id,
    new_date: date | None = None,
    reason: str | None = None,
    *,
    auth: dict | None = None,
) -> dict:
    session = _find_session(plan_state, session_id)
    if session is None:
        return {"success": False, "message": f"לא נמצא מפגש עם מזהה {session_id}."}

    earliest, latest = _scheduling_window(plan_state)

    if new_date is not None:
        if new_date < earliest or new_date > latest:
            return {
                "success": False,
                "message": "לא ניתן לתזמן לתאריך הזה - הוא בעבר או קרוב מדי למבחן.",
            }
        target_date = new_date
    else:
        target_date = _pick_least_loaded_date(plan_state, earliest, latest, exclude_session_id=session_id)
        if target_date is None:
            return {"success": False, "message": "אין עוד ימים פנויים לפני המבחן."}

    if plan_state["persistence"]["enabled"]:
        db_fields = {"study_date": target_date, "completed": False, "skipped": False}
        if reason:
            db_fields["feedback"] = reason
        try:
            db_row = database_service.update_study_session(auth, session_id, **db_fields)
        except database_service.DatabaseError as error:
            return {"success": False, "message": f"עדכון בשרת נכשל: {error}"}
        last_updated = db_row["last_updated"]
    else:
        last_updated = date.today()

    old_date = session["date"]
    session["date"] = target_date
    session["completed"] = False
    session["skipped"] = False
    if reason:
        session["feedback"] = reason
    session["last_updated"] = last_updated

    return {
        "success": True,
        "message": (
            f"המפגש '{session['topic']}' הועבר מ-{old_date.isoformat()} "
            f"ל-{target_date.isoformat()}."
        ),
        "session_id": session_id,
        "old_date": old_date.isoformat(),
        "new_date": target_date.isoformat(),
    }


def _add_session(
    plan_state: dict, topic: str, session_type: str, target_date, minutes, *, auth: dict | None = None
) -> dict:
    earliest, latest = _scheduling_window(plan_state)

    if target_date is not None:
        if target_date < earliest or target_date > latest:
            return {"success": False, "message": "לא ניתן להוסיף מפגש לתאריך הזה."}
        chosen_date = target_date
    else:
        chosen_date = _pick_least_loaded_date(plan_state, earliest, latest)
        if chosen_date is None:
            return {"success": False, "message": "אין עוד ימים פנויים לפני המבחן."}

    session_minutes = minutes or max(MIN_SESSION_MINUTES, plan_state["daily_minutes"] // 3)

    new_session = {
        "session_id": str(uuid.uuid4()),
        "topic": topic,
        "date": chosen_date,
        "minutes": session_minutes,
        "task": build_task_instruction(topic, session_type),
        "session_type": session_type,
        "completed": False,
        "skipped": False,
        "feedback": None,
        "last_updated": date.today(),
    }

    persistence = plan_state["persistence"]
    if persistence["enabled"]:
        try:
            database_service.save_study_sessions(auth, persistence["plan_id"], [new_session])
        except database_service.DatabaseError as error:
            return {"success": False, "message": f"הוספת המפגש נכשלה בשרת: {error}"}

    plan_state["sessions"].append(new_session)

    return {
        "success": True,
        "message": f"נוסף מפגש {session_type} לנושא '{topic}' בתאריך {chosen_date.isoformat()}.",
        "session_id": new_session["session_id"],
        "date": chosen_date.isoformat(),
    }


def add_review_session(
    plan_state: dict,
    topic: str,
    target_date: date | None = None,
    minutes: int | None = None,
    *,
    auth: dict | None = None,
) -> dict:
    return _add_session(plan_state, topic, "review", target_date, minutes, auth=auth)


def add_practice_session(
    plan_state: dict,
    topic: str,
    target_date: date | None = None,
    minutes: int | None = None,
    *,
    auth: dict | None = None,
) -> dict:
    return _add_session(plan_state, topic, "practice", target_date, minutes, auth=auth)


def summarize_progress(plan_state: dict, *, auth: dict | None = None) -> dict:
    sessions = plan_state["sessions"]
    completed = sum(1 for s in sessions if s["completed"])
    skipped = sum(1 for s in sessions if s["skipped"])
    total = len(sessions)

    topics: dict[str, dict] = {}
    for session in sessions:
        stats = topics.setdefault(session["topic"], {"total": 0, "completed": 0})
        stats["total"] += 1
        if session["completed"]:
            stats["completed"] += 1

    return {
        "success": True,
        "total_sessions": total,
        "completed": completed,
        "skipped": skipped,
        "pending": total - completed - skipped,
        "days_left": (plan_state["exam_date"] - date.today()).days,
        "topics": topics,
    }


def get_today_schedule(plan_state: dict, *, auth: dict | None = None) -> dict:
    today = date.today()
    sessions_today = [s for s in plan_state["sessions"] if s["date"] == today]
    return {"success": True, "date": today, "sessions": sessions_today}


def get_remaining_topics(plan_state: dict, *, auth: dict | None = None) -> dict:
    topics = sorted({s["topic"] for s in plan_state["sessions"] if not s["completed"]})
    return {"success": True, "topics": topics}


TOOL_DISPATCH = {
    "mark_session_completed": mark_session_completed,
    "mark_session_skipped": mark_session_skipped,
    "update_session_feedback": update_session_feedback,
    "reschedule_session": reschedule_session,
    "add_review_session": add_review_session,
    "add_practice_session": add_practice_session,
    "summarize_progress": summarize_progress,
    "get_today_schedule": get_today_schedule,
    "get_remaining_topics": get_remaining_topics,
}

_DATE_PARAMS = ("new_date", "target_date")


def _dispatch_tool(name: str, tool_input: dict, plan_state: dict, auth: dict | None = None) -> dict:
    handler = TOOL_DISPATCH.get(name)
    if handler is None:
        return {"success": False, "message": f"כלי לא מוכר: {name}"}

    kwargs = dict(tool_input)
    for param in _DATE_PARAMS:
        if kwargs.get(param):
            kwargs[param] = date.fromisoformat(kwargs[param])

    try:
        return handler(plan_state, auth=auth, **kwargs)
    except TypeError as error:
        return {"success": False, "message": f"פרמטרים שגויים לכלי {name}: {error}"}


TOOL_DEFINITIONS = [
    {
        "name": "mark_session_completed",
        "description": (
            "Marks a study session as completed. Use when the student says "
            "they finished, did, or studied a specific session."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "The id of the session to mark completed."},
                "feedback": {"type": "string", "description": "Optional short note on how it went."},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "mark_session_skipped",
        "description": (
            "Marks a study session as skipped/not done. Use when the "
            "student says they missed or didn't do a specific session."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "The id of the session to mark skipped."},
                "reason": {"type": "string", "description": "Optional reason the student gave."},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "update_session_feedback",
        "description": "Records the student's feedback on a specific session without changing its completion status.",
        "input_schema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "The id of the session."},
                "feedback": {"type": "string", "description": "The feedback to record."},
            },
            "required": ["session_id", "feedback"],
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "Moves a session to a different date. Omit new_date to let the "
            "scheduler automatically pick the least-loaded available day "
            "before the exam, so no single day gets overloaded."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "The id of the session to move."},
                "new_date": {"type": "string", "description": "Target date as YYYY-MM-DD. Optional."},
                "reason": {"type": "string", "description": "Optional short reason, stored as feedback."},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "add_review_session",
        "description": (
            "Adds a new review session for a topic - use when the student "
            "needs another pass at something already in the plan. Omit "
            "target_date to auto-pick the least-loaded available day."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "The topic to review."},
                "target_date": {"type": "string", "description": "Date as YYYY-MM-DD. Optional."},
                "minutes": {"type": "integer", "description": "Session length in minutes. Optional."},
            },
            "required": ["topic"],
        },
    },
    {
        "name": "add_practice_session",
        "description": (
            "Adds a new practice session for a topic - use when the "
            "student wants more exercises on something, e.g. after "
            "expressing they still don't understand it. Omit target_date "
            "to auto-pick the least-loaded available day."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "The topic to practice."},
                "target_date": {"type": "string", "description": "Date as YYYY-MM-DD. Optional."},
                "minutes": {"type": "integer", "description": "Session length in minutes. Optional."},
            },
            "required": ["topic"],
        },
    },
    {
        "name": "summarize_progress",
        "description": "Returns counts of completed/skipped/pending sessions per topic and days left until the exam.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_today_schedule",
        "description": "Returns the sessions scheduled for today.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_remaining_topics",
        "description": "Returns the topics that still have at least one incomplete session.",
        "input_schema": {"type": "object", "properties": {}},
    },
]


# ---------------------------------------------------------------------------
# The agent loop
# ---------------------------------------------------------------------------

def run_agent_turn(
    plan_state: dict,
    chat_messages: list[dict],
    system_prompt: str,
    user_message: str,
    auth: dict | None = None,
) -> dict:
    """
    Drives one full agent turn: sends the user's message to Claude together
    with the available tools, executes any tools Claude decides to call
    (mutating plan_state in place as a side effect), and returns the final
    natural-language reply once Claude is done reasoning/acting.

    chat_messages is the long-term, cross-turn conversation history. It is
    only mutated once this turn fully succeeds (the new user message plus
    the final assistant reply are appended) - the intermediate tool_use /
    tool_result exchange stays local to this call and is never persisted,
    since the plan itself (re-embedded in the system prompt every turn)
    already reflects whatever the tools just changed. This also means a
    failure mid-turn leaves chat_messages untouched, so the caller can
    retry cleanly without any rollback bookkeeping of its own. A tool that
    already ran and mutated plan_state before a later failure keeps its
    effect - it genuinely happened, even if Claude never got to narrate it.

    Only the last MAX_CHAT_HISTORY_FOR_CLAUDE messages are sent to Claude
    per turn - chat_messages itself (and thus the DB and on-screen display,
    when persistence is enabled) keeps the complete history regardless.
    """

    history_for_claude = chat_messages[-MAX_CHAT_HISTORY_FOR_CLAUDE:]
    working_messages = list(history_for_claude) + [{"role": "user", "content": user_message}]
    tool_log = []

    response = agent_service.send_message(system_prompt, working_messages, tools=TOOL_DEFINITIONS)
    rounds = 0

    while response.stop_reason == "tool_use" and rounds < MAX_TOOL_ROUNDS:
        rounds += 1
        working_messages.append({"role": "assistant", "content": response.content})

        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue

            result = _dispatch_tool(block.name, block.input, plan_state, auth=auth)
            tool_log.append({"tool": block.name, "input": block.input, "result": result})
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": json.dumps(result, ensure_ascii=False, default=str),
                "is_error": not result.get("success", True),
            })

        working_messages.append({"role": "user", "content": tool_results})
        response = agent_service.send_message(system_prompt, working_messages, tools=TOOL_DEFINITIONS)

    final_text = "".join(
        block.text for block in response.content if block.type == "text"
    ).strip()

    if not final_text:
        final_text = "בוצע." if tool_log else "לא הצלחתי לנסח תשובה, אפשר לנסות לשאול אחרת?"

    chat_messages.append({"role": "user", "content": user_message})
    chat_messages.append({"role": "assistant", "content": final_text})

    if plan_state["persistence"]["enabled"]:
        plan_id = plan_state["persistence"]["plan_id"]
        try:
            database_service.save_chat_message(auth, plan_id, "user", user_message)
            database_service.save_chat_message(auth, plan_id, "assistant", final_text)
        except database_service.DatabaseError:
            # The reply already succeeded and any tool-driven plan change
            # already persisted above - a lost chat-log line doesn't corrupt
            # shared state, so it's swallowed here rather than discarding an
            # otherwise-successful turn.
            pass

    return {"reply": final_text, "tool_calls": tool_log}
