from unittest.mock import MagicMock, patch

import pytest
from supabase_auth.errors import AuthApiError, AuthSessionMissingError, AuthWeakPasswordError

import supabase_service as svc


def _set_env(monkeypatch, url="https://example.supabase.co", key="anon-key"):
    monkeypatch.setenv("SUPABASE_URL", url)
    monkeypatch.setenv("SUPABASE_ANON_KEY", key)


class TestIsConfigured:
    def test_true_when_both_env_vars_set(self, monkeypatch):
        _set_env(monkeypatch)
        assert svc.is_configured() is True

    def test_false_when_url_missing(self, monkeypatch):
        _set_env(monkeypatch)
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        assert svc.is_configured() is False

    def test_false_when_both_missing(self, monkeypatch):
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
        assert svc.is_configured() is False


class TestSignIn:
    @patch("supabase_service.create_client")
    def test_generic_error_for_wrong_password(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        client = MagicMock()
        client.auth.sign_in_with_password.side_effect = AuthApiError(
            "Invalid login credentials", 400, "invalid_grant"
        )
        mock_create.return_value = client

        with pytest.raises(svc.AuthError) as exc_info:
            svc.sign_in("a@example.com", "wrong-password")
        assert str(exc_info.value) == "אימייל או סיסמה שגויים."

    @patch("supabase_service.create_client")
    def test_generic_error_for_no_such_user(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        client = MagicMock()
        client.auth.sign_in_with_password.side_effect = AuthApiError(
            "User not found", 400, "user_not_found"
        )
        mock_create.return_value = client

        with pytest.raises(svc.AuthError) as exc_info:
            svc.sign_in("nobody@example.com", "whatever")

        # Identical message to the wrong-password case above - a login
        # error must never reveal whether the account exists.
        assert str(exc_info.value) == "אימייל או סיסמה שגויים."


class TestSignUp:
    @patch("supabase_service.create_client")
    def test_returns_session_when_present(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        client = MagicMock()
        user = MagicMock(id="user-1", email="a@example.com")
        session = MagicMock(
            access_token="at", refresh_token="rt", expires_at=1_900_000_000,
            expires_in=3600, user=user,
        )
        client.auth.sign_up.return_value = MagicMock(session=session)
        mock_create.return_value = client

        result = svc.sign_up("a@example.com", "pw123456", "שם", "י'")

        assert result.user_id == "user-1"
        assert result.access_token == "at"
        assert result.refresh_token == "rt"

    @patch("supabase_service.create_client")
    def test_raises_email_confirmation_required_when_no_session(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        client = MagicMock()
        client.auth.sign_up.return_value = MagicMock(session=None)
        mock_create.return_value = client

        with pytest.raises(svc.EmailConfirmationRequiredError):
            svc.sign_up("a@example.com", "pw123456", "שם", "י'")

    @patch("supabase_service.create_client")
    def test_already_registered_gets_a_distinct_message(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        client = MagicMock()
        client.auth.sign_up.side_effect = AuthApiError(
            "User already registered", 400, "user_already_exists"
        )
        mock_create.return_value = client

        with pytest.raises(svc.AuthError) as exc_info:
            svc.sign_up("a@example.com", "pw123456", "שם", "י'")
        assert "קיים כבר חשבון" in str(exc_info.value)

    @patch("supabase_service.create_client")
    def test_email_rate_limit_gets_a_distinct_message(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        client = MagicMock()
        client.auth.sign_up.side_effect = AuthApiError(
            "email rate limit exceeded", 429, "over_email_send_rate_limit"
        )
        mock_create.return_value = client

        with pytest.raises(svc.AuthError) as exc_info:
            svc.sign_up("a@example.com", "pw123456", "שם", "י'")
        assert "יותר מדי בקשות" in str(exc_info.value)

    @patch("supabase_service.create_client")
    def test_weak_password_is_caught_not_left_to_crash(self, mock_create, monkeypatch):
        """
        Regression test: AuthWeakPasswordError (and the rest of the
        CustomAuthError family - AuthSessionMissingError, etc.) are siblings
        of AuthApiError under the shared GoTrueAuthError base, NOT a
        subclass of it. Catching only AuthApiError let this crash the app
        uncaught in a live test - every gotrue call must catch the shared
        base instead.
        """
        _set_env(monkeypatch)
        client = MagicMock()
        client.auth.sign_up.side_effect = AuthWeakPasswordError(
            "Password should be at least 6 characters.", 422, ["length"]
        )
        mock_create.return_value = client

        with pytest.raises(svc.AuthError) as exc_info:
            svc.sign_up("a@example.com", "12345", "שם", "י'")
        assert "6 תווים" in str(exc_info.value)

    @patch("supabase_service.create_client")
    def test_build_user_client_catches_the_full_gotrue_error_family(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        client = MagicMock()
        client.auth.set_session.side_effect = AuthSessionMissingError()
        mock_create.return_value = client

        with pytest.raises(svc.AuthError):
            svc.build_user_client("expired-token", "")


class TestSignOut:
    @patch("supabase_service.create_client")
    def test_scopes_a_fresh_client_to_the_session_then_signs_out(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        client = MagicMock()
        mock_create.return_value = client

        svc.sign_out("access-token", "refresh-token")

        client.auth.set_session.assert_called_once_with("access-token", "refresh-token")
        client.auth.sign_out.assert_called_once()

    @patch("supabase_service.create_client")
    def test_never_raises_even_if_the_server_call_fails(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        client = MagicMock()
        client.auth.sign_out.side_effect = AuthApiError("boom", 500, None)
        mock_create.return_value = client

        svc.sign_out("access-token", "refresh-token")  # must not raise


class TestNoSharedAuthenticatedClient:
    """
    Direct regression test for the cross-session-leak constraint: Streamlit
    runs one process shared by every concurrent browser tab, so every
    authenticated operation must get its own client rather than reusing one
    that another user's session was ever attached to.
    """

    @patch("supabase_service.create_client")
    def test_build_user_client_creates_an_independent_client_per_call(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        mock_create.side_effect = lambda *args, **kwargs: MagicMock()

        client_a = svc.build_user_client("token-a", "refresh-a")
        client_b = svc.build_user_client("token-b", "refresh-b")

        assert mock_create.call_count == 2
        assert client_a is not client_b
        client_a.auth.set_session.assert_called_once_with("token-a", "refresh-a")
        client_b.auth.set_session.assert_called_once_with("token-b", "refresh-b")


class TestRequestPasswordReset:
    @patch("supabase_service.create_client")
    def test_swallows_errors_to_avoid_revealing_account_existence(self, mock_create, monkeypatch):
        _set_env(monkeypatch)
        client = MagicMock()
        client.auth.reset_password_for_email.side_effect = AuthApiError("not found", 400, None)
        mock_create.return_value = client

        svc.request_password_reset("nobody@example.com")  # must not raise
