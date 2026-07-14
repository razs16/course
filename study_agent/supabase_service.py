"""
The only module allowed to talk to Supabase Auth. It owns client
construction and pure auth operations (sign up, sign in, sign out, password
reset requests, session lookup/refresh) - no table queries live here, see
database_service.py for that.

Concurrency/safety note: Streamlit runs ONE Python process shared by every
concurrent browser tab, and only st.session_state is per-tab - module-level
globals are shared by everyone hitting the same server process. So this
module never keeps a client that has had an auth call made on it anywhere
but a local variable inside a single function call. build_user_client
builds a fresh client per call and lets it be garbage-collected on return;
nothing here is cached at module scope except the immutable
SUPABASE_URL/SUPABASE_ANON_KEY strings themselves, which carry no per-user
secret and are safe to share.
"""

import os
import time
from dataclasses import dataclass

from dotenv import load_dotenv
from supabase import Client, ClientOptions, create_client
from supabase_auth.errors import AuthError as GoTrueAuthError

# AuthApiError (HTTP-response failures, e.g. rate limits) and the
# CustomAuthError family (client-side validation failures like a weak
# password or a missing session) are siblings under GoTrueAuthError, NOT
# a subclass relationship - catching only AuthApiError missed the latter
# entirely and let them crash the app uncaught. Every gotrue call below
# catches this shared base instead.

load_dotenv()


class SupabaseServiceError(Exception):
    """Base error for this module."""


class SupabaseConfigError(SupabaseServiceError):
    """Raised when SUPABASE_URL/SUPABASE_ANON_KEY are missing."""


class AuthError(SupabaseServiceError):
    """Raised for any sign-up/sign-in/session failure with a user-safe message."""


class EmailConfirmationRequiredError(AuthError):
    """Raised when sign-up succeeded but Supabase requires email confirmation
    before issuing a session, so there is no access token to act on yet."""


@dataclass
class AuthSession:
    user_id: str
    email: str
    access_token: str
    refresh_token: str
    expires_at: int  # unix epoch seconds


def is_configured() -> bool:
    return bool(_get_url() and _get_anon_key())


def _get_url() -> str:
    return (os.environ.get("SUPABASE_URL") or "").strip()


def _get_anon_key() -> str:
    return (os.environ.get("SUPABASE_ANON_KEY") or "").strip()


def _require_config() -> tuple[str, str]:
    url, anon_key = _get_url(), _get_anon_key()
    if not url or not anon_key:
        raise SupabaseConfigError(
            "Missing SUPABASE_URL/SUPABASE_ANON_KEY. Add them to .env to enable "
            "accounts and persistence, or leave them unset to run in local "
            "development mode."
        )
    return url, anon_key


def _new_client() -> Client:
    """Builds a fresh, unauthenticated (anon-key-only) client. Never cached -
    callers that need an authenticated client use build_user_client instead."""

    url, anon_key = _require_config()
    options = ClientOptions(auto_refresh_token=False, persist_session=False)
    return create_client(url, anon_key, options=options)


def build_user_client(access_token: str, refresh_token: str) -> Client:
    """
    Builds a fresh client scoped to one user's session for exactly one
    caller's use (database_service.py calls this once per operation, never
    storing the result). client.auth.set_session(...) is the mechanism that
    actually rewires the client's internal postgrest headers to the user's
    JWT - passing headers via ClientOptions at construction does NOT work,
    since Client.__init__ unconditionally overwrites options.headers with the
    anon-key auth headers afterward.
    """

    client = _new_client()
    try:
        client.auth.set_session(access_token, refresh_token)
    except GoTrueAuthError as error:
        raise AuthError("ההתחברות פגה, יש להתחבר מחדש.") from error
    return client


def _session_from_response(response) -> AuthSession:
    session = response.session
    if session is None:
        raise EmailConfirmationRequiredError(
            "נשלח מייל אימות לכתובת שהזנתם. יש לאשר את החשבון ואז להתחבר."
        )

    return AuthSession(
        user_id=session.user.id,
        email=session.user.email or "",
        access_token=session.access_token,
        refresh_token=session.refresh_token,
        expires_at=session.expires_at or int(time.time()) + session.expires_in,
    )


def sign_up(email: str, password: str, full_name: str, grade: str) -> AuthSession:
    client = _new_client()
    try:
        # full_name/grade ride along as user metadata so the
        # on_auth_user_created DB trigger (see migrations/0001_init.sql) can
        # populate the profiles row it creates immediately - the app's own
        # database_service.create_profile call right after this still
        # upserts the same values as the authoritative source, in case the
        # trigger isn't present yet on an older/not-yet-migrated project.
        response = client.auth.sign_up({
            "email": email,
            "password": password,
            "options": {"data": {"full_name": full_name, "grade": grade}},
        })
    except GoTrueAuthError as error:
        code = getattr(error, "code", None)
        status = getattr(error, "status", None)

        if "already registered" in str(error).lower() or "already exists" in str(error).lower():
            raise AuthError("קיים כבר חשבון עם כתובת האימייל הזו.") from error
        if code == "over_email_send_rate_limit" or status == 429:
            # Supabase's built-in email sender (used for the confirmation
            # email) has a low default rate limit - this is a real, expected
            # condition under bursty signups, not an unknown failure, so it
            # gets its own message rather than the fully generic one below.
            raise AuthError("יותר מדי בקשות הרשמה בזמן קצר. נסו שוב בעוד כמה דקות.") from error
        if code == "weak_password":
            raise AuthError("הסיסמה חלשה מדי - נדרשים לפחות 6 תווים.") from error
        raise AuthError("ההרשמה נכשלה. נסו שוב מאוחר יותר.") from error

    return _session_from_response(response)


def sign_in(email: str, password: str) -> AuthSession:
    client = _new_client()
    try:
        response = client.auth.sign_in_with_password({"email": email, "password": password})
    except GoTrueAuthError as error:
        # Deliberately the SAME message for "no such user" and "wrong
        # password" - a login error must never reveal account existence.
        raise AuthError("אימייל או סיסמה שגויים.") from error

    return _session_from_response(response)


def sign_out(access_token: str, refresh_token: str) -> None:
    try:
        client = build_user_client(access_token, refresh_token)
        client.auth.sign_out()
    except (AuthError, GoTrueAuthError):
        # Best-effort: the caller is already clearing local session state
        # regardless, so a server-side revoke failure shouldn't block logout.
        pass


def request_password_reset(email: str) -> None:
    client = _new_client()
    try:
        client.auth.reset_password_for_email(email)
    except GoTrueAuthError:
        # Never reveal whether the address matched an account - swallow and
        # let the caller show the same generic "email sent if it exists" copy.
        pass


def get_authenticated_user(access_token: str) -> dict | None:
    client = _new_client()
    try:
        response = client.auth.get_user(access_token)
    except GoTrueAuthError:
        return None

    if response is None:
        return None

    return {"id": response.user.id, "email": response.user.email}


def refresh_session(refresh_token: str) -> AuthSession:
    client = _new_client()
    try:
        response = client.auth.refresh_session(refresh_token)
    except GoTrueAuthError as error:
        raise AuthError("ההתחברות פגה, יש להתחבר מחדש.") from error

    return _session_from_response(response)
