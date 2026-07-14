import time

import streamlit as st
import streamlit.components.v1 as components
from datetime import date

from study_agent import build_study_plan, split_material, calculate_days_left
from prompts import build_agent_system_prompt
from agent_service import AgentServiceError, is_debug_enabled
from study_agent_runtime import create_plan_state, run_agent_turn
import supabase_service
import database_service

st.set_page_config(page_title="מתכנן הלמידה", page_icon="📚", layout="centered")

st.markdown(
    """
    <style>
    label, .stCaption, [data-testid="stMarkdownContainer"] p,
    [data-testid="stMarkdownContainer"] li, [data-testid="stChatMessageContent"] {
        direction: rtl;
        text-align: right;
    }
    .st-key-chat_fab_btn button {
        position: fixed;
        bottom: 28px;
        left: 28px;
        z-index: 999;
        width: 56px;
        height: 56px;
        border-radius: 50%;
        font-size: 22px;
        padding: 0;
        box-shadow: 0 4px 14px rgba(0, 0, 0, 0.25);
    }
    </style>
    """,
    unsafe_allow_html=True,
)

st.session_state.setdefault("plan", None)
st.session_state.setdefault("chat_open", False)
st.session_state.setdefault("chat_display", [])
st.session_state.setdefault("chat_api_messages", [])
st.session_state.setdefault("chat_error", None)
st.session_state.setdefault("last_tool_calls", [])

# Auth/persistence state. `auth` holds ONLY the authenticated session and
# user id (access_token, refresh_token, expires_at, user_id, email) - never
# a password. `profile` mirrors the profiles table row (full_name, grade)
# for the logged-in user. `_bootstrapped` guards the one-time-per-login load
# from the database into the rest of session_state.
st.session_state.setdefault("auth", None)
st.session_state.setdefault("auth_screen", "login")
st.session_state.setdefault("profile", None)
st.session_state.setdefault("pending_profile", None)
st.session_state.setdefault("_bootstrapped", False)
st.session_state.setdefault("bootstrap_error", None)

GRADE_OPTIONS = ["ז'", "ח'", "ט'", "י'", "י״א", "י״ב"]

SESSION_TYPE_LABELS = {
    "learn": "🆕 למידה ראשונית",
    "review": "🔁 חזרה",
    "practice": "✍️ תרגול",
    "quiz": "🧠 בוחן עצמי",
    "mock_exam": "📝 סימולציה",
}


def _welcome_message(name: str, subject: str) -> dict:
    return {
        "role": "assistant",
        "content": (
            f"היי {name}, אני מכיר את תוכנית הלימוד שלך ואני כאן "
            f"כדי לעזור לך להתכונן למבחן ב{subject}. אפשר גם לעדכן "
            f"אותי על התקדמות ואני אתאים את התוכנית. במה תרצה/י להתמקד?"
        ),
    }


def _auth_session_to_dict(session: supabase_service.AuthSession) -> dict:
    return {
        "access_token": session.access_token,
        "refresh_token": session.refresh_token,
        "expires_at": session.expires_at,
        "user_id": session.user_id,
        "email": session.email,
    }


def _clear_session_for_logout():
    for key in (
        "auth", "profile", "pending_profile", "plan", "chat_display",
        "chat_api_messages", "chat_error", "last_tool_calls", "student_profile",
        "_bootstrapped", "chat_open", "bootstrap_error",
    ):
        st.session_state.pop(key, None)
    st.session_state.auth_screen = "login"


# ---------------------------------------------------------------------------
# Auth screens (shown only when Supabase is configured and no one is logged in)
# ---------------------------------------------------------------------------

def render_login_screen():
    with st.form("login_form"):
        email = st.text_input("אימייל")
        password = st.text_input("סיסמה", type="password")
        submitted = st.form_submit_button("התחברות", use_container_width=True, type="primary")

    if not submitted:
        return

    if not email.strip() or not password:
        st.error("יש להזין אימייל וסיסמה.")
        return

    try:
        session = supabase_service.sign_in(email.strip(), password)
    except supabase_service.AuthError as error:
        st.error(str(error))
        return

    st.session_state.auth = _auth_session_to_dict(session)
    st.session_state._bootstrapped = False
    st.rerun()


def render_signup_screen():
    with st.form("signup_form"):
        full_name = st.text_input("שם מלא")
        email = st.text_input("אימייל")
        password = st.text_input("סיסמה", type="password")
        password_confirm = st.text_input("אימות סיסמה", type="password")
        grade = st.selectbox("כיתה", GRADE_OPTIONS, index=None, placeholder="בחרו כיתה")
        submitted = st.form_submit_button("הרשמה", use_container_width=True, type="primary")

    if submitted:
        errors = []
        if not full_name.strip():
            errors.append("יש להזין שם מלא.")
        if not email.strip():
            errors.append("יש להזין אימייל.")
        if not password:
            errors.append("יש להזין סיסמה.")
        elif len(password) < 6:
            errors.append("הסיסמה חייבת להכיל לפחות 6 תווים.")
        elif password != password_confirm:
            errors.append("הסיסמאות אינן תואמות.")
        if grade is None:
            errors.append("יש לבחור כיתה.")

        if errors:
            st.error("לא ניתן להירשם. יש להשלים את השדות הבאים:")
            for error in errors:
                st.write(f"• {error}")
            return

        try:
            session = supabase_service.sign_up(email.strip(), password, full_name.strip(), grade)
        except supabase_service.EmailConfirmationRequiredError as error:
            st.info(str(error))
            return
        except supabase_service.AuthError as error:
            st.error(str(error))
            return

        # Mark as authenticated regardless of what happens next: sign_up
        # itself succeeded, and the top-level bootstrap flow (which runs
        # right after this rerun) is the single place that decides whether
        # the profile row is ready, needs auto-creating, or needs the
        # student to complete it - avoids duplicating that logic here too.
        st.session_state.auth = _auth_session_to_dict(session)
        st.session_state._bootstrapped = False
        st.toast("✅ נרשמת בהצלחה!")
        st.rerun()


def render_forgot_password_screen():
    with st.form("forgot_password_form"):
        email = st.text_input("אימייל")
        submitted = st.form_submit_button(
            "שליחת קישור לאיפוס סיסמה", use_container_width=True, type="primary"
        )

    if submitted:
        if email.strip():
            supabase_service.request_password_reset(email.strip())

        # Same message regardless of whether the address matched an account -
        # a password-reset form must never reveal account existence either.
        st.success("אם קיים חשבון עם כתובת האימייל הזו, נשלח אליו מייל לאיפוס הסיסמה.")


def render_auth_screens():
    st.title("📚 מתכנן הלמידה של פיתגורז")

    tabs = [("login", "התחברות"), ("signup", "הרשמה"), ("forgot_password", "שכחתי סיסמה")]
    cols = st.columns(len(tabs))
    for col, (key, label) in zip(cols, tabs):
        with col:
            button_type = "primary" if st.session_state.auth_screen == key else "secondary"
            if st.button(label, use_container_width=True, type=button_type, key=f"auth_tab_{key}"):
                st.session_state.auth_screen = key
                st.rerun()

    screen = st.session_state.auth_screen
    if screen == "signup":
        render_signup_screen()
    elif screen == "forgot_password":
        render_forgot_password_screen()
    else:
        render_login_screen()


# ---------------------------------------------------------------------------
# Session refresh + DB bootstrap
# ---------------------------------------------------------------------------

def _refresh_auth_if_needed():
    auth = st.session_state.auth
    if auth is None or time.time() < auth["expires_at"] - 60:
        return

    try:
        session = supabase_service.refresh_session(auth["refresh_token"])
    except supabase_service.AuthError:
        _clear_session_for_logout()
        return

    st.session_state.auth = _auth_session_to_dict(session)


def _load_plan_into_session_state(auth: dict):
    plan_row = database_service.load_active_study_plan(auth)
    if plan_row is None:
        st.session_state.plan = None
        return

    sessions = database_service.load_study_sessions(auth, plan_row["id"])
    persistence = {"enabled": True, "user_id": auth["user_id"], "plan_id": plan_row["id"]}
    st.session_state.plan = create_plan_state(
        exam_date=plan_row["exam_date"],
        daily_minutes=plan_row["daily_minutes"],
        sessions=sessions,
        persistence=persistence,
    )
    st.session_state.student_profile = {
        "name": st.session_state.profile["full_name"],
        "grade": st.session_state.profile["grade"],
        "subject": plan_row["subject"],
        "confidence": plan_row["confidence"],
        "difficult_topics": plan_row["difficult_topics"],
    }

    history = database_service.load_chat_history(auth, plan_row["id"])
    st.session_state.chat_api_messages = list(history)
    st.session_state.chat_display = list(history) if history else [
        _welcome_message(st.session_state.student_profile["name"], plan_row["subject"])
    ]


def _bootstrap_from_db():
    """
    Runs once per login. Every database call in here is deliberately inside
    one try/except: an uncaught DatabaseError (e.g. PGRST205 when the
    migration was never run) would otherwise propagate all the way up
    through Streamlit's script execution and print a raw traceback in the
    browser instead of a Hebrew error message - that's the exact bug this
    guards against.
    """

    auth = st.session_state.auth

    try:
        database_service.ensure_schema_ready(auth)
        profile = database_service.load_profile(auth)

        if profile is None or not profile.get("full_name") or not profile.get("grade"):
            # The on_auth_user_created DB trigger (migrations/0001_init.sql)
            # should already have created this row - if it's still missing
            # or incomplete (trigger not yet applied on this project, or a
            # pre-existing auth user from before the trigger existed), create
            # or complete it automatically instead of leaving the student
            # stuck on an unhandled gap.
            fallback_name = (profile or {}).get("full_name") or auth.get("email") or ""
            fallback_grade = (profile or {}).get("grade")
            profile = database_service.create_profile(auth, fallback_name, fallback_grade)
    except database_service.SchemaMissingError as error:
        st.session_state.bootstrap_error = str(error)
        return
    except database_service.DatabaseError as error:
        st.session_state.bootstrap_error = f"טעינת הנתונים נכשלה. נסו שוב מאוחר יותר. ({error})"
        return

    if not profile.get("full_name") or not profile.get("grade"):
        # Still incomplete even after the automatic attempt above (e.g. no
        # email on the auth user either) - this is the one case that
        # genuinely needs the student's input, so ask for it explicitly
        # rather than guessing further.
        st.session_state.pending_profile = {
            "auth": auth, "full_name": profile.get("full_name") or "", "grade": profile.get("grade"),
        }
        return

    st.session_state.profile = {"full_name": profile["full_name"], "grade": profile["grade"]}

    try:
        _load_plan_into_session_state(auth)
    except database_service.SchemaMissingError as error:
        st.session_state.bootstrap_error = str(error)
    except database_service.DatabaseError as error:
        st.session_state.bootstrap_error = f"טעינת הנתונים נכשלה. נסו שוב מאוחר יותר. ({error})"


# ---------------------------------------------------------------------------
# Study plan intake + display (unchanged local-dev behavior when Supabase
# isn't configured; writes through to the database otherwise)
# ---------------------------------------------------------------------------

def render_intake_form():
    st.title("📚 מתכנן הלמידה של פיתגורז")
    st.caption("מלאו את הפרטים ונבנה לכם תוכנית למידה אישית למבחן.")

    with st.container(border=True):
        st.subheader("👤 פרטי התלמיד")
        col1, col2 = st.columns(2)
        with col1:
            name = st.text_input("שם מלא", placeholder="הקלידו שם מלא")
        with col2:
            grade = st.selectbox(
                "כיתה",
                GRADE_OPTIONS,
                index=None,
                placeholder="בחרו כיתה",
            )

    with st.container(border=True):
        st.subheader("📖 פרטי המבחן")
        col1, col2 = st.columns(2)
        with col1:
            subject = st.selectbox(
                "מקצוע",
                ["מתמטיקה", "אנגלית", "לשון", "פיזיקה", "כימיה", "אחר"],
                index=None,
                placeholder="בחרו מקצוע",
            )
        with col2:
            exam_date = st.date_input(
                "תאריך המבחן",
                value=None,
                min_value=date.today(),
                format="DD/MM/YYYY",
            )

        material = st.text_area(
            "מה החומר למבחן?",
            placeholder="לדוגמה: משוואות, פונקציות, אחוזים...",
            height=120,
        )

        available_topics = split_material(material)

        # The multiselect's options change on every rerun as the student
        # edits the material field above. If a previously-selected topic
        # falls out of the new options list, Streamlit raises rather than
        # silently dropping it - so prune the stored selection ourselves
        # before the widget renders.
        if "difficult_topics_select" in st.session_state:
            st.session_state.difficult_topics_select = [
                topic
                for topic in st.session_state.difficult_topics_select
                if topic in available_topics
            ]

        difficult_topics = st.multiselect(
            "אילו נושאים הכי קשים לך?",
            options=available_topics,
            key="difficult_topics_select",
            placeholder="בחרו מהנושאים שהוזנו למעלה",
        )

        col3, col4 = st.columns(2)
        with col3:
            daily_minutes = st.slider(
                "⏱️ דקות למידה ביום", min_value=15, max_value=120, value=45, step=15
            )
        with col4:
            confidence = st.slider("📊 עד כמה החומר ברור לך?", min_value=1, max_value=5, value=3)

    if st.button("🚀 בנה לי תוכנית למידה", use_container_width=True, type="primary"):
        errors = []

        if not name.strip():
            errors.append("יש להזין שם מלא.")

        if grade is None:
            errors.append("יש לבחור כיתה.")

        if subject is None:
            errors.append("יש לבחור מקצוע.")

        if exam_date is None:
            errors.append("יש לבחור תאריך מבחן.")

        if not material.strip():
            errors.append("יש להזין את החומר למבחן.")

        if errors:
            st.error("לא ניתן להתקדם. יש להשלים את השדות הבאים:")

            for error in errors:
                st.write(f"• {error}")

            return

        sessions = build_study_plan(
            exam_date=exam_date,
            material=material,
            daily_minutes=daily_minutes,
            difficult_topics=difficult_topics,
            confidence=confidence,
        )

        if not sessions:
            st.error("לא ניתן היה לבנות תוכנית לימוד. בדקו שתאריך המבחן עדיין לא הגיע.")
            return

        auth = st.session_state.auth
        if auth is not None:
            try:
                plan_row = database_service.create_study_plan(
                    auth,
                    subject=subject,
                    exam_date_value=exam_date,
                    daily_minutes=daily_minutes,
                    confidence=confidence,
                    difficult_topics=difficult_topics,
                )
                database_service.save_study_sessions(auth, plan_row["id"], sessions)
            except database_service.DatabaseError as error:
                st.error(f"שמירת התוכנית נכשלה: {error}")
                return

            # DB is the source of truth - reload rather than trusting the
            # freshly-built local `sessions` list directly.
            _load_plan_into_session_state(auth)
        else:
            # plan is the agent's whole working memory: the session records
            # plus the scheduling boundaries its tools need (exam_date caps
            # how far sessions can be moved/added, daily_minutes bounds new
            # ones). No persistence backing it in local development mode.
            st.session_state.plan = create_plan_state(
                exam_date=exam_date, daily_minutes=daily_minutes, sessions=sessions
            )
            st.session_state.student_profile = {
                "name": name,
                "grade": grade,
                "subject": subject,
                "confidence": confidence,
                "difficult_topics": difficult_topics,
            }
            st.session_state.chat_display = [_welcome_message(name, subject)]
            st.session_state.chat_api_messages = []

        st.session_state.chat_open = False
        st.toast("✅ התוכנית נבנתה בהצלחה!")
        st.rerun()


def render_plan():
    plan_state = st.session_state.plan
    profile = st.session_state.student_profile
    days_left = calculate_days_left(plan_state["exam_date"])

    components.html(
        """
        <script>
        const main = window.parent.document.querySelector('[data-testid="stMain"]');
        if (main) { main.scrollTo(0, 0); }
        </script>
        """,
        height=0,
    )

    header_col, logout_col = st.columns([5, 1])
    with header_col:
        st.title("📚 תוכנית הלמידה שלך")
    with logout_col:
        if st.session_state.auth is not None and st.button("🚪 התנתקות", key="logout_btn"):
            auth = st.session_state.auth
            supabase_service.sign_out(auth["access_token"], auth["refresh_token"])
            _clear_session_for_logout()
            st.rerun()

    st.caption(
        f"{profile['name']} · {profile['subject']} · "
        f"מבחן ב-{plan_state['exam_date'].strftime('%d/%m/%Y')} "
        f"({days_left} ימים נותרו)"
    )

    sessions_by_date = {}
    for session in plan_state["sessions"]:
        sessions_by_date.setdefault(session["date"], []).append(session)

    for day_date in sorted(sessions_by_date):
        with st.container(border=True):
            st.markdown(f"**📅 {day_date.strftime('%d/%m/%Y')}**")
            day_sessions = sessions_by_date[day_date]

            for index, session in enumerate(day_sessions):
                if index > 0:
                    st.divider()

                type_label = SESSION_TYPE_LABELS.get(session.get("session_type"), "")
                status_badge = ""
                if session["completed"]:
                    status_badge = " ✅"
                elif session["skipped"]:
                    status_badge = " ⏭️"

                st.markdown(f"**📌 {session['topic']}** · {type_label}{status_badge}")
                st.caption(f"⏱ {session['minutes']} דקות · {session['task']}")

                if session.get("feedback"):
                    st.caption(f"💬 {session['feedback']}")


def render_chat_fab():
    if st.button("💬", key="chat_fab_btn"):
        st.session_state.chat_open = True
        st.rerun()


@st.dialog("💬 שיחה עם עוזר הלמידה")
def render_chat_dialog():
    col1, col2 = st.columns([5, 1])
    with col2:
        if st.button("✕", key="chat_close_btn", use_container_width=True):
            st.session_state.chat_open = False
            st.rerun()

    with st.container(height=340):
        for message in st.session_state.chat_display:
            with st.chat_message(message["role"]):
                st.write(message["content"])

    # A failed send from the previous run is shown once, right where the
    # student can immediately retry, then cleared so it doesn't linger.
    if st.session_state.chat_error:
        st.error(st.session_state.chat_error)
        st.session_state.chat_error = None

    with st.form(key="chat_form", clear_on_submit=True):
        user_message = st.text_input(
            "הודעה", placeholder="כתבו הודעה...", label_visibility="collapsed"
        )
        sent = st.form_submit_button("שלח", use_container_width=True)

    if sent and user_message.strip():
        st.session_state.chat_display.append({"role": "user", "content": user_message})

        plan_state = st.session_state.plan
        profile = st.session_state.student_profile
        system_prompt = build_agent_system_prompt(
            name=profile["name"],
            grade=profile["grade"],
            subject=profile["subject"],
            exam_date=plan_state["exam_date"],
            days_left=calculate_days_left(plan_state["exam_date"]),
            confidence=profile["confidence"],
            difficult_topics=profile["difficult_topics"],
            daily_minutes=plan_state["daily_minutes"],
            plan_state=plan_state,
        )

        with st.spinner("חושב..."):
            try:
                result = run_agent_turn(
                    plan_state=plan_state,
                    chat_messages=st.session_state.chat_api_messages,
                    system_prompt=system_prompt,
                    user_message=user_message,
                    auth=st.session_state.auth,
                )
            except AgentServiceError as error:
                # run_agent_turn never mutates chat_api_messages until the
                # whole turn succeeds, so there is nothing to roll back here.
                st.session_state.chat_error = str(error)
                st.session_state.chat_open = True
                st.rerun()

        st.session_state.chat_display.append({"role": "assistant", "content": result["reply"]})
        st.session_state.last_tool_calls = result["tool_calls"]
        st.session_state.chat_open = True

        st.rerun()


def render_debug_panel():
    # Developer-only: gated behind the same DEBUG flag agent_service uses
    # for verbose API errors, collapsed by default, and limited to the last
    # turn's tool calls - never the API key or the system prompt, which may
    # contain the student's full plan and personal details.
    if not is_debug_enabled():
        return

    with st.expander("🛠️ Debug: last tool calls", expanded=False):
        tool_calls = st.session_state.last_tool_calls
        if not tool_calls:
            st.caption("No tool calls in the last agent turn.")
            return

        for call in tool_calls:
            success = call["result"].get("success", True)
            icon = "✅" if success else "❌"
            st.markdown(f"{icon} **{call['tool']}**")
            st.json({"input": call["input"], "result": call["result"]})


def render_bootstrap_error_screen():
    st.title("📚 מתכנן הלמידה של פיתגורז")
    st.error("החיבור לבסיס הנתונים נכשל כרגע. נסו שוב מאוחר יותר, או פנו לתמיכה.")

    # The detailed, technical message (e.g. naming the exact migration file
    # that needs to run) is developer-facing only - gated behind the same
    # DEBUG flag as the tool-call debug panel, never shown to the student.
    if is_debug_enabled():
        st.caption("Developer detail (DEBUG=true):")
        st.code(st.session_state.bootstrap_error)

    if st.button("ניסיון חוזר", type="primary"):
        st.session_state.bootstrap_error = None
        st.session_state._bootstrapped = False
        st.rerun()


def render_pending_profile_screen():
    st.title("📚 מתכנן הלמידה של פיתגורז")
    st.warning("צריך להשלים כמה פרטים לפני שממשיכים:")
    pending = st.session_state.pending_profile
    full_name = st.text_input("שם מלא", value=pending.get("full_name") or "")
    grade = st.selectbox("כיתה", GRADE_OPTIONS, index=None, placeholder="בחרו כיתה")

    if st.button("שמירה", type="primary"):
        if not full_name.strip() or grade is None:
            st.error("יש להזין שם מלא ולבחור כיתה.")
            return
        try:
            database_service.create_profile(pending["auth"], full_name.strip(), grade)
        except database_service.SchemaMissingError as error:
            st.session_state.bootstrap_error = str(error)
        except database_service.DatabaseError:
            st.error("שמירת הפרופיל נכשלה. נסו מאוחר יותר.")
        else:
            st.session_state.pending_profile = None
            st.session_state._bootstrapped = False
            st.rerun()


# ---------------------------------------------------------------------------
# Top-level flow
# ---------------------------------------------------------------------------

supabase_enabled = supabase_service.is_configured()

if supabase_enabled:
    _refresh_auth_if_needed()

    if st.session_state.auth is None:
        render_auth_screens()
        st.stop()

    if not st.session_state._bootstrapped:
        _bootstrap_from_db()
        st.session_state._bootstrapped = True

    if st.session_state.bootstrap_error:
        render_bootstrap_error_screen()
        st.stop()

    if st.session_state.pending_profile:
        render_pending_profile_screen()
        st.stop()
else:
    st.info(
        "⚠️ מצב פיתוח מקומי: אין חשבונות ואין שמירה קבועה של הנתונים. "
        "הוסיפו SUPABASE_URL ו-SUPABASE_ANON_KEY לקובץ .env כדי להפעיל "
        "התחברות ושמירה קבועה."
    )

if st.session_state.plan is None:
    render_intake_form()
else:
    render_plan()
    render_debug_panel()
    render_chat_fab()

    if st.session_state.chat_open:
        render_chat_dialog()
