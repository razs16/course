import os
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

import database_service

APP_PATH = os.path.join(os.path.dirname(__file__), "..", "app.py")

FAKE_AUTH = {
    "access_token": "at", "refresh_token": "rt", "user_id": "user-1",
    "email": "a@example.com", "expires_at": 9_999_999_999,
}


def _configured_app(monkeypatch) -> AppTest:
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key")
    at = AppTest.from_file(APP_PATH)
    at.session_state["auth"] = dict(FAKE_AUTH)
    return at


class TestAuthGating:
    def test_shows_login_screen_when_configured_and_not_authenticated(self, monkeypatch):
        monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
        monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-key")

        at = AppTest.from_file(APP_PATH)
        at.run()

        assert not at.exception
        titles = [t.value for t in at.title]
        assert any("מתכנן הלמידה" in title for title in titles)

        buttons = [b.label for b in at.button]
        assert "התחברות" in buttons
        # The study-plan intake form's own button must not be reachable
        # before the student is authenticated.
        assert "🚀 בנה לי תוכנית למידה" not in buttons

    def test_shows_intake_form_directly_in_local_dev_mode(self, monkeypatch):
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)

        at = AppTest.from_file(APP_PATH)
        at.run()

        assert not at.exception
        infos = [i.value for i in at.info]
        assert any("מצב פיתוח מקומי" in info for info in infos)

        buttons = [b.label for b in at.button]
        assert "🚀 בנה לי תוכנית למידה" in buttons


class TestSchemaBootstrapFailure:
    """
    Regression coverage for the exact live bug: PGRST205 ('Could not find
    the table ... in the schema cache') propagating uncaught through
    Streamlit's script execution and printing a raw traceback instead of a
    Hebrew error message.
    """

    def test_missing_schema_shows_a_clean_error_not_a_crash(self, monkeypatch):
        at = _configured_app(monkeypatch)

        with patch.object(
            database_service, "ensure_schema_ready",
            side_effect=database_service.SchemaMissingError(database_service.MIGRATION_HINT),
        ):
            at.run()

        assert not at.exception
        errors = [e.value for e in at.error]
        assert any("בסיס הנתונים" in error for error in errors)
        # The technical, developer-facing detail (naming the migration
        # file) must NOT appear in the student-facing message by default.
        assert not any("0001_init.sql" in error for error in errors)

    def test_missing_schema_detail_visible_only_in_debug_mode(self, monkeypatch):
        monkeypatch.setenv("DEBUG", "true")
        at = _configured_app(monkeypatch)

        with patch.object(
            database_service, "ensure_schema_ready",
            side_effect=database_service.SchemaMissingError(database_service.MIGRATION_HINT),
        ):
            at.run()

        assert not at.exception
        code_blocks = [c.value for c in at.code]
        assert any("0001_init.sql" in block for block in code_blocks)

    def test_generic_database_failure_also_shows_a_clean_error(self, monkeypatch):
        at = _configured_app(monkeypatch)

        with patch.object(
            database_service, "ensure_schema_ready",
            side_effect=database_service.DatabaseError("connection reset"),
        ):
            at.run()

        assert not at.exception
        errors = [e.value for e in at.error]
        assert any("נסו שוב" in error for error in errors)


class TestMissingProfileRow:
    def test_missing_profile_row_is_created_automatically(self, monkeypatch):
        at = _configured_app(monkeypatch)

        with (
            patch.object(database_service, "ensure_schema_ready"),
            patch.object(database_service, "load_profile", return_value=None) as mock_load,
            patch.object(
                database_service, "create_profile",
                return_value={"full_name": "a@example.com", "grade": None},
            ) as mock_create,
        ):
            at.run()

        assert not at.exception
        mock_load.assert_called_once()
        # Auto-created with a placeholder (the auth email) rather than
        # leaving the student stuck on an unhandled gap.
        mock_create.assert_called_once_with(FAKE_AUTH, "a@example.com", None)

    def test_profile_still_incomplete_after_auto_create_prompts_for_completion(self, monkeypatch):
        at = _configured_app(monkeypatch)

        with (
            patch.object(database_service, "ensure_schema_ready"),
            patch.object(database_service, "load_profile", return_value=None),
            patch.object(
                database_service, "create_profile",
                return_value={"full_name": "a@example.com", "grade": None},
            ),
        ):
            at.run()

        assert not at.exception
        assert at.session_state["pending_profile"] is not None
        warnings = [w.value for w in at.warning]
        assert any("להשלים" in warning for warning in warnings)

    def test_complete_profile_row_bootstraps_straight_through(self, monkeypatch):
        at = _configured_app(monkeypatch)

        with (
            patch.object(database_service, "ensure_schema_ready"),
            patch.object(
                database_service, "load_profile",
                return_value={"full_name": "דני", "grade": "י'"},
            ),
            patch.object(database_service, "load_active_study_plan", return_value=None),
        ):
            at.run()

        assert not at.exception
        assert at.session_state["pending_profile"] is None
        assert at.session_state["bootstrap_error"] is None
        # No active plan yet -> lands on the intake form, not stuck anywhere.
        buttons = [b.label for b in at.button]
        assert "🚀 בנה לי תוכנית למידה" in buttons
