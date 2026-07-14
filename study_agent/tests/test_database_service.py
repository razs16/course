from datetime import date
from unittest.mock import MagicMock, patch

import pytest
from postgrest.exceptions import APIError

import database_service as db

AUTH = {"access_token": "at", "refresh_token": "rt", "user_id": "user-1"}


def _configure_chain(client, path, data):
    """Walks client.table(...).<path[0]>().<path[1]>()... and sets the final
    .execute() call's return value - path is the method names called after
    .table(), e.g. ["select", "eq", "limit"]."""

    node = client.table.return_value
    for name in path:
        node = getattr(node, name).return_value
    node.execute.return_value = MagicMock(data=data)


def _configure_chain_error(client, path, error):
    node = client.table.return_value
    for name in path:
        node = getattr(node, name).return_value
    node.execute.side_effect = error


@pytest.fixture
def client():
    return MagicMock()


@pytest.fixture(autouse=True)
def _patch_build_user_client(client, monkeypatch):
    monkeypatch.setattr(db.supabase_service, "build_user_client", lambda *a, **k: client)
    return client


class TestCreateProfile:
    def test_returns_the_upserted_row(self, client):
        _configure_chain(client, ["upsert"], [{"id": "user-1", "full_name": "דני", "grade": "י'"}])
        row = db.create_profile(AUTH, "דני", "י'")
        assert row["full_name"] == "דני"

    def test_upserts_on_conflict_id_not_a_plain_insert(self, client):
        # Must be an upsert, not a plain insert: the on_auth_user_created DB
        # trigger already created this row by the time the app calls this,
        # so a plain insert would hit a duplicate-key conflict every time.
        _configure_chain(client, ["upsert"], [{"id": "user-1", "full_name": "דני", "grade": "י'"}])
        db.create_profile(AUTH, "דני", "י'")
        client.table.return_value.upsert.assert_called_once_with(
            {"id": "user-1", "full_name": "דני", "grade": "י'"}, on_conflict="id"
        )
        client.table.return_value.insert.assert_not_called()

    def test_raises_on_empty_response(self, client):
        _configure_chain(client, ["upsert"], [])
        with pytest.raises(db.DatabaseError):
            db.create_profile(AUTH, "דני", "י'")

    def test_raises_on_api_error(self, client):
        _configure_chain_error(client, ["upsert"], APIError({"message": "boom"}))
        with pytest.raises(db.DatabaseError):
            db.create_profile(AUTH, "דני", "י'")


class TestSchemaMissing:
    """
    Direct regression tests for the PGRST205 ('Could not find the table ...
    in the schema cache') failure mode - the exact error reported live when
    migrations/0001_init.sql had never been run against the project.
    """

    def _schema_missing_error(self):
        return APIError({
            "code": "PGRST205",
            "message": "Could not find the table 'public.profiles' in the schema cache",
            "details": None,
            "hint": None,
        })

    def test_ensure_schema_ready_raises_schema_missing_error(self, client):
        _configure_chain_error(client, ["select", "limit"], self._schema_missing_error())
        with pytest.raises(db.SchemaMissingError) as exc_info:
            db.ensure_schema_ready(AUTH)
        assert "0001_init.sql" in str(exc_info.value)

    def test_ensure_schema_ready_passes_when_table_exists(self, client):
        _configure_chain(client, ["select", "limit"], [{"id": "user-1"}])
        db.ensure_schema_ready(AUTH)  # must not raise

    def test_any_query_hitting_pgrst205_raises_schema_missing_not_generic_error(self, client):
        _configure_chain_error(client, ["select", "eq", "limit"], self._schema_missing_error())
        with pytest.raises(db.SchemaMissingError):
            db.load_profile(AUTH)

    def test_other_api_errors_stay_generic_database_errors(self, client):
        _configure_chain_error(
            client, ["select", "eq", "limit"],
            APIError({"code": "PGRST100", "message": "some other failure", "details": None, "hint": None}),
        )
        with pytest.raises(db.DatabaseError) as exc_info:
            db.load_profile(AUTH)
        assert not isinstance(exc_info.value, db.SchemaMissingError)


class TestLoadProfile:
    def test_returns_none_when_missing(self, client):
        _configure_chain(client, ["select", "eq", "limit"], [])
        assert db.load_profile(AUTH) is None

    def test_returns_row_when_present(self, client):
        _configure_chain(
            client, ["select", "eq", "limit"], [{"id": "user-1", "full_name": "דני", "grade": "י'"}]
        )
        row = db.load_profile(AUTH)
        assert row["grade"] == "י'"


class TestStudyPlans:
    def test_create_study_plan_parses_exam_date_back_to_a_date(self, client):
        _configure_chain(client, ["insert"], [{
            "id": "plan-1", "user_id": "user-1", "subject": "מתמטיקה",
            "exam_date": "2026-08-01", "daily_minutes": 45, "confidence": 3,
            "difficult_topics": ["פונקציות"], "status": "active",
        }])

        plan = db.create_study_plan(AUTH, "מתמטיקה", date(2026, 8, 1), 45, 3, ["פונקציות"])

        assert plan["exam_date"] == date(2026, 8, 1)
        assert plan["id"] == "plan-1"

    def test_load_active_study_plan_returns_none_when_no_active_plan(self, client):
        _configure_chain(client, ["select", "eq", "eq", "limit"], [])
        assert db.load_active_study_plan(AUTH) is None

    def test_delete_study_plan_filters_by_id_and_user_id(self, client):
        _configure_chain(client, ["delete", "eq", "eq"], [{"id": "plan-1"}])

        db.delete_study_plan(AUTH, "plan-1")

        client.table.return_value.delete.return_value.eq.assert_called_once_with("id", "plan-1")
        client.table.return_value.delete.return_value.eq.return_value.eq.assert_called_once_with(
            "user_id", "user-1"
        )

    def test_delete_study_plan_raises_when_nothing_matched(self, client):
        _configure_chain(client, ["delete", "eq", "eq"], [])
        with pytest.raises(db.DatabaseError):
            db.delete_study_plan(AUTH, "plan-1")


class TestStudySessionsRoundTrip:
    def test_save_and_load_round_trip_field_mapping(self, client):
        session = {
            "session_id": "s1", "topic": "פונקציות", "date": date(2026, 7, 14),
            "minutes": 20, "task": "לתרגל", "session_type": "practice",
            "completed": False, "skipped": False, "feedback": None, "last_updated": None,
        }
        inserted_row = {
            "id": "s1", "plan_id": "plan-1", "user_id": "user-1", "study_date": "2026-07-14",
            "topic": "פונקציות", "minutes": 20, "task": "לתרגל", "session_type": "practice",
            "completed": False, "skipped": False, "feedback": None, "last_updated": None,
        }
        _configure_chain(client, ["insert"], [inserted_row])

        saved = db.save_study_sessions(AUTH, "plan-1", [session])
        assert saved[0]["session_id"] == "s1"
        assert saved[0]["date"] == date(2026, 7, 14)

        _configure_chain(client, ["select", "eq", "order"], [inserted_row])
        loaded = db.load_study_sessions(AUTH, "plan-1")
        assert loaded[0] == saved[0]

    def test_save_study_sessions_raises_when_insert_count_is_short(self, client):
        session_a = {
            "session_id": "s1", "topic": "A", "date": date(2026, 7, 14), "minutes": 10,
            "task": "t", "session_type": "practice", "completed": False, "skipped": False,
            "feedback": None, "last_updated": None,
        }
        session_b = {**session_a, "session_id": "s2"}
        # Only one of the two rows "landed" - must not be treated as success.
        _configure_chain(client, ["insert"], [{
            "id": "s1", "plan_id": "plan-1", "user_id": "user-1", "study_date": "2026-07-14",
            "topic": "A", "minutes": 10, "task": "t", "session_type": "practice",
            "completed": False, "skipped": False, "feedback": None, "last_updated": None,
        }])

        with pytest.raises(db.DatabaseError):
            db.save_study_sessions(AUTH, "plan-1", [session_a, session_b])

    def test_update_study_session_raises_on_silent_no_op(self, client):
        # Empty data with no exception at all - the exact "looks like
        # success but wasn't" case a write must catch explicitly.
        _configure_chain(client, ["update", "eq", "eq"], [])
        with pytest.raises(db.DatabaseError):
            db.mark_session_completed(AUTH, "missing-session")

    def test_mark_session_completed_sets_completed_and_clears_skipped(self, client):
        _configure_chain(client, ["update", "eq", "eq"], [{
            "id": "s1", "plan_id": "plan-1", "user_id": "user-1", "study_date": "2026-07-14",
            "topic": "A", "minutes": 10, "task": "t", "session_type": "practice",
            "completed": True, "skipped": False, "feedback": "קל", "last_updated": "2026-07-13T12:00:00+00:00",
        }])

        row = db.mark_session_completed(AUTH, "s1", feedback="קל")

        assert row["completed"] is True
        assert row["skipped"] is False
        assert row["last_updated"] == date(2026, 7, 13)
        payload = client.table.return_value.update.call_args[0][0]
        assert payload["completed"] is True
        assert payload["skipped"] is False


class TestChatMessages:
    def test_save_chat_message_raises_on_empty_response(self, client):
        _configure_chain(client, ["insert"], [])
        with pytest.raises(db.DatabaseError):
            db.save_chat_message(AUTH, "plan-1", "user", "היי")

    def test_load_chat_history_maps_role_and_content_only(self, client):
        _configure_chain(client, ["select", "eq", "order"], [
            {"role": "user", "content": "היי", "created_at": "2026-07-13T12:00:00+00:00"},
            {"role": "assistant", "content": "שלום", "created_at": "2026-07-13T12:00:05+00:00"},
        ])

        history = db.load_chat_history(AUTH, "plan-1")

        assert history == [
            {"role": "user", "content": "היי"},
            {"role": "assistant", "content": "שלום"},
        ]
