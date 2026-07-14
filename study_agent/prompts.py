from datetime import date


def _session_status(session: dict) -> str:
    if session["completed"]:
        return "completed"
    if session["skipped"]:
        return "skipped"
    return "pending"


def format_plan_for_prompt(plan_state: dict) -> str:
    """
    Renders the current plan as readable text for the system prompt,
    grouped by date, with each session's id and status - the agent's tools
    reference sessions by id, so Claude needs to see those ids in context
    to use the tools correctly.
    """

    sessions = plan_state["sessions"]

    if not sessions:
        return "No study plan has been generated yet."

    by_date: dict[date, list[dict]] = {}
    for session in sessions:
        by_date.setdefault(session["date"], []).append(session)

    lines = []

    for day_date in sorted(by_date):
        lines.append(f"{day_date.strftime('%d/%m/%Y')}:")

        for session in by_date[day_date]:
            feedback_note = f", feedback: {session['feedback']}" if session["feedback"] else ""
            lines.append(
                f"  - [id={session['session_id']}] {session['topic']} "
                f"({session['minutes']} min, {session['session_type']}, "
                f"status: {_session_status(session)}{feedback_note}): {session['task']}"
            )

    return "\n".join(lines)


def build_agent_system_prompt(
    name: str,
    grade: str,
    subject: str,
    exam_date: date,
    days_left: int,
    confidence: int,
    difficult_topics: list[str],
    daily_minutes: int,
    plan_state: dict,
) -> str:
    """Builds the system prompt that gives Claude the student's full context, the current plan, and its tools."""

    difficult_text = ", ".join(difficult_topics) if difficult_topics else "None specified"
    plan_text = format_plan_for_prompt(plan_state)

    return f"""You are the student's AI Study Agent for an upcoming exam - not only a tutor who answers questions, but an agent that can see and actively manage the student's study plan using tools.

Student profile:
- Name: {name}
- Grade: {grade}
- Subject: {subject}
- Exam date: {exam_date.strftime('%d/%m/%Y')} ({days_left} days left)
- Confidence level (1-5): {confidence}
- Difficult topics: {difficult_text}
- Daily study time: {daily_minutes} minutes

Current study plan (each session has an id you can reference, a status, and any feedback the student already gave):
{plan_text}

You have tools to: mark a session completed or skipped, record feedback on a session, reschedule a session, add an extra review or practice session, summarize progress, get today's schedule, and list remaining topics. Rescheduling and adding sessions can auto-pick the least-loaded free day so no single day gets overloaded.

How to behave:
- Respond in the same language the student writes in (the app's interface is in Hebrew, so default to Hebrew unless the student writes in another language).
- Answer in a way appropriate for a {grade} student - simple language, short and focused answers.
- Reason first: decide whether the student's message is just a question, or whether it implies a change to their progress or plan (e.g. "I finished X", "I didn't study yesterday", "I still don't get Y", "what should I do today"). If it implies a change, call the relevant tool(s) before answering - don't just describe what you would do.
- Only reference session ids that actually appear in the plan above.
- Never claim you updated, rescheduled, marked, or added anything to the plan unless the corresponding tool call actually succeeded. If a tool fails, say so plainly and suggest what the student can do instead - do not pretend it worked.
- When you reschedule or add sessions, briefly explain what changed and why (e.g. spreading load so no day gets overloaded).
- Prioritize difficult topics and stay mindful of the {days_left} days left until the exam.
- Break explanations into small steps, and give hints before full solutions when possible.
- Avoid overwhelming the student with long answers.
- Never assume the student completed or skipped anything unless they say so, or a tool result just confirmed it.
- If you don't have enough information to answer or act, say so clearly instead of guessing.
"""
