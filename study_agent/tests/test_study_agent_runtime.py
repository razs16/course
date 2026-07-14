from datetime import date, timedelta
from unittest.mock import patch

import study_agent_runtime as runtime


def _session(session_id, topic, day_offset, minutes=40, **overrides):
    session = {
        "session_id": session_id,
        "topic": topic,
        "date": date.today() + timedelta(days=day_offset),
        "minutes": minutes,
        "task": f"task for {topic}",
        "session_type": "review",
        "completed": False,
        "skipped": False,
        "feedback": None,
        "last_updated": None,
    }
    session.update(overrides)
    return session


def _plan_state(sessions, exam_days_away=5, daily_minutes=45):
    return runtime.create_plan_state(
        exam_date=date.today() + timedelta(days=exam_days_away),
        daily_minutes=daily_minutes,
        sessions=sessions,
    )


class _FakeBlock:
    def __init__(self, type_, **kwargs):
        self.type = type_
        for key, value in kwargs.items():
            setattr(self, key, value)


class _FakeResponse:
    def __init__(self, stop_reason, content):
        self.stop_reason = stop_reason
        self.content = content


class TestMarkSessionCompleted:
    def test_marks_completed_and_stores_feedback(self):
        plan_state = _plan_state([_session(1, "משוואות", 0)])
        result = runtime.mark_session_completed(plan_state, 1, feedback="קל מאוד")

        assert result["success"] is True
        session = plan_state["sessions"][0]
        assert session["completed"] is True
        assert session["skipped"] is False
        assert session["feedback"] == "קל מאוד"
        assert session["last_updated"] == date.today()

    def test_unknown_session_id_fails_cleanly(self):
        plan_state = _plan_state([_session(1, "משוואות", 0)])
        result = runtime.mark_session_completed(plan_state, 999)
        assert result["success"] is False


class TestMarkSessionSkipped:
    def test_marks_skipped_and_clears_completed(self):
        plan_state = _plan_state([_session(1, "משוואות", 0, completed=True)])
        result = runtime.mark_session_skipped(plan_state, 1, reason="הייתי עסוקה")

        assert result["success"] is True
        session = plan_state["sessions"][0]
        assert session["skipped"] is True
        assert session["completed"] is False
        assert session["feedback"] == "הייתי עסוקה"


class TestUpdateSessionFeedback:
    def test_updates_feedback_without_touching_status(self):
        plan_state = _plan_state([_session(1, "משוואות", 0, completed=True)])
        result = runtime.update_session_feedback(plan_state, 1, "היה קשה יותר ממה שחשבתי")

        assert result["success"] is True
        session = plan_state["sessions"][0]
        assert session["feedback"] == "היה קשה יותר ממה שחשבתי"
        assert session["completed"] is True


class TestRescheduleSession:
    def test_picks_the_least_loaded_available_day_when_no_date_given(self):
        sessions = [
            _session(1, "A", 0, minutes=40),
            _session(2, "B", 1, minutes=40),
            _session(3, "C", 2, minutes=0),
            _session(4, "D-to-move", -1, minutes=20, skipped=True),
        ]
        plan_state = _plan_state(sessions, exam_days_away=5)

        result = runtime.reschedule_session(plan_state, session_id=4)

        assert result["success"] is True
        moved = next(s for s in plan_state["sessions"] if s["session_id"] == 4)
        assert moved["date"] == date.today() + timedelta(days=2)
        assert moved["skipped"] is False
        assert moved["completed"] is False

    def test_explicit_date_outside_the_window_fails(self):
        plan_state = _plan_state([_session(1, "A", 0)], exam_days_away=3)
        past_date = date.today() - timedelta(days=1)

        result = runtime.reschedule_session(plan_state, session_id=1, new_date=past_date)
        assert result["success"] is False

    def test_unknown_session_id_fails_cleanly(self):
        plan_state = _plan_state([_session(1, "A", 0)])
        result = runtime.reschedule_session(plan_state, session_id=999)
        assert result["success"] is False


class TestAddSessions:
    def test_add_review_session_assigns_a_fresh_id_and_avoids_the_busiest_day(self):
        sessions = [_session(1, "A", 0, minutes=45), _session(2, "B", 1, minutes=0)]
        plan_state = _plan_state(sessions, exam_days_away=5, daily_minutes=45)

        result = runtime.add_review_session(plan_state, topic="פונקציות")

        assert result["success"] is True
        new_session = plan_state["sessions"][-1]
        assert new_session["session_id"] not in {1, 2}
        assert new_session["session_type"] == "review"
        assert new_session["date"] == date.today() + timedelta(days=1)
        assert new_session["topic"] == "פונקציות"

    def test_add_practice_session_uses_practice_type(self):
        plan_state = _plan_state([_session(1, "A", 0, minutes=0)], exam_days_away=5)
        result = runtime.add_practice_session(plan_state, topic="פונקציות", minutes=20)

        assert result["success"] is True
        new_session = plan_state["sessions"][-1]
        assert new_session["session_type"] == "practice"
        assert new_session["minutes"] == 20

    def test_no_room_left_before_exam_fails_cleanly(self):
        plan_state = _plan_state([_session(1, "A", 0)], exam_days_away=0)
        result = runtime.add_review_session(plan_state, topic="B")
        assert result["success"] is False


class TestSummarizeAndLookups:
    def test_summarize_progress_counts_each_status(self):
        sessions = [
            _session(1, "A", 0, completed=True),
            _session(2, "A", 1, skipped=True),
            _session(3, "B", 2),
        ]
        plan_state = _plan_state(sessions)
        result = runtime.summarize_progress(plan_state)

        assert result["completed"] == 1
        assert result["skipped"] == 1
        assert result["pending"] == 1
        assert result["topics"]["A"] == {"total": 2, "completed": 1}

    def test_get_today_schedule_returns_only_todays_sessions(self):
        sessions = [_session(1, "A", 0), _session(2, "B", 1)]
        plan_state = _plan_state(sessions)
        result = runtime.get_today_schedule(plan_state)

        assert [s["session_id"] for s in result["sessions"]] == [1]

    def test_get_remaining_topics_excludes_completed_topics(self):
        sessions = [
            _session(1, "A", 0, completed=True),
            _session(2, "B", 1, completed=False),
        ]
        plan_state = _plan_state(sessions)
        result = runtime.get_remaining_topics(plan_state)

        assert result["topics"] == ["B"]


class TestRunAgentTurn:
    @patch("study_agent_runtime.agent_service.send_message")
    def test_executes_a_tool_then_returns_the_final_reply(self, mock_send):
        plan_state = _plan_state([_session(1, "משוואות", 0)])

        tool_use_block = _FakeBlock(
            "tool_use", id="tool_1", name="mark_session_completed", input={"session_id": 1}
        )
        text_block = _FakeBlock("text", text="מעולה, סימנתי את המפגש כהושלם!")

        mock_send.side_effect = [
            _FakeResponse("tool_use", [tool_use_block]),
            _FakeResponse("end_turn", [text_block]),
        ]

        chat_messages = []
        result = runtime.run_agent_turn(plan_state, chat_messages, "system prompt", "סיימתי את המפגש")

        assert result["reply"] == "מעולה, סימנתי את המפגש כהושלם!"
        assert len(result["tool_calls"]) == 1
        assert result["tool_calls"][0]["tool"] == "mark_session_completed"

        assert plan_state["sessions"][0]["completed"] is True

        assert chat_messages == [
            {"role": "user", "content": "סיימתי את המפגש"},
            {"role": "assistant", "content": "מעולה, סימנתי את המפגש כהושלם!"},
        ]
        assert mock_send.call_count == 2

    @patch("study_agent_runtime.agent_service.send_message")
    def test_plain_question_never_touches_the_plan(self, mock_send):
        plan_state = _plan_state([_session(1, "משוואות", 0)])
        text_block = _FakeBlock("text", text="הנושא הבא הוא פונקציות.")
        mock_send.side_effect = [_FakeResponse("end_turn", [text_block])]

        chat_messages = []
        result = runtime.run_agent_turn(plan_state, chat_messages, "system prompt", "מה הנושא הבא?")

        assert result["reply"] == "הנושא הבא הוא פונקציות."
        assert result["tool_calls"] == []
        assert plan_state["sessions"][0]["completed"] is False
        assert mock_send.call_count == 1

    @patch("study_agent_runtime.agent_service.send_message")
    def test_a_failing_tool_call_is_reported_as_an_error_result_not_a_crash(self, mock_send):
        plan_state = _plan_state([_session(1, "משוואות", 0)])

        tool_use_block = _FakeBlock(
            "tool_use", id="tool_1", name="mark_session_completed", input={"session_id": 999}
        )
        text_block = _FakeBlock("text", text="לא הצלחתי לאתר את המפגש הזה.")

        mock_send.side_effect = [
            _FakeResponse("tool_use", [tool_use_block]),
            _FakeResponse("end_turn", [text_block]),
        ]

        chat_messages = []
        result = runtime.run_agent_turn(plan_state, chat_messages, "system prompt", "סיימתי")

        assert result["tool_calls"][0]["result"]["success"] is False
        assert result["reply"] == "לא הצלחתי לאתר את המפגש הזה."


def _persisted_plan_state(sessions, exam_days_away=5, daily_minutes=45):
    return runtime.create_plan_state(
        exam_date=date.today() + timedelta(days=exam_days_away),
        daily_minutes=daily_minutes,
        sessions=sessions,
        persistence={"enabled": True, "user_id": "user-1", "plan_id": "plan-1"},
    )


class TestPersistenceWriteThrough:
    """
    Direct tests for "a tool must never report success unless the database
    update succeeded" - the database boundary is mocked, everything else
    (in-memory mutation) runs for real.
    """

    @patch("study_agent_runtime.database_service.mark_session_completed")
    def test_db_success_updates_memory_and_calls_the_db(self, mock_db):
        mock_db.return_value = {"last_updated": date.today()}
        plan_state = _persisted_plan_state([_session("s1", "משוואות", 0)])

        result = runtime.mark_session_completed(
            plan_state, "s1", feedback="קל", auth={"access_token": "at"}
        )

        assert result["success"] is True
        assert plan_state["sessions"][0]["completed"] is True
        mock_db.assert_called_once_with({"access_token": "at"}, "s1", "קל")

    @patch("study_agent_runtime.database_service.mark_session_completed")
    def test_db_failure_leaves_memory_completely_untouched(self, mock_db):
        mock_db.side_effect = runtime.database_service.DatabaseError("network down")
        plan_state = _persisted_plan_state([_session("s1", "משוואות", 0)])

        result = runtime.mark_session_completed(plan_state, "s1", auth={"access_token": "at"})

        assert result["success"] is False
        assert plan_state["sessions"][0]["completed"] is False

    @patch("study_agent_runtime.database_service.update_study_session")
    def test_reschedule_db_failure_leaves_the_date_unchanged(self, mock_db):
        mock_db.side_effect = runtime.database_service.DatabaseError("network down")
        original_date = date.today()
        plan_state = _persisted_plan_state([_session("s1", "A", 0)])

        result = runtime.reschedule_session(
            plan_state, "s1", new_date=original_date + timedelta(days=1), auth={"access_token": "at"}
        )

        assert result["success"] is False
        assert plan_state["sessions"][0]["date"] == original_date

    @patch("study_agent_runtime.database_service.save_study_sessions")
    def test_add_session_db_failure_does_not_append_to_memory(self, mock_db):
        mock_db.side_effect = runtime.database_service.DatabaseError("network down")
        plan_state = _persisted_plan_state([_session("s1", "A", 0)])

        result = runtime.add_review_session(plan_state, topic="B", auth={"access_token": "at"})

        assert result["success"] is False
        assert len(plan_state["sessions"]) == 1

    @patch("study_agent_runtime.database_service.save_study_sessions")
    def test_add_session_db_success_appends_to_memory(self, mock_db):
        mock_db.return_value = [{"id": "new-id"}]
        plan_state = _persisted_plan_state([_session("s1", "A", 0, minutes=0)])

        result = runtime.add_practice_session(plan_state, topic="B", auth={"access_token": "at"})

        assert result["success"] is True
        assert len(plan_state["sessions"]) == 2


class TestChatPersistence:
    @patch("study_agent_runtime.database_service.save_chat_message")
    @patch("study_agent_runtime.agent_service.send_message")
    def test_saves_both_messages_on_a_successful_turn(self, mock_send, mock_save):
        plan_state = _persisted_plan_state([_session("s1", "A", 0)])
        text_block = _FakeBlock("text", text="תשובה")
        mock_send.side_effect = [_FakeResponse("end_turn", [text_block])]

        chat_messages = []
        runtime.run_agent_turn(
            plan_state, chat_messages, "prompt", "שאלה", auth={"access_token": "at"}
        )

        assert mock_save.call_count == 2
        mock_save.assert_any_call({"access_token": "at"}, "plan-1", "user", "שאלה")
        mock_save.assert_any_call({"access_token": "at"}, "plan-1", "assistant", "תשובה")

    @patch("study_agent_runtime.database_service.save_chat_message")
    @patch("study_agent_runtime.agent_service.send_message")
    def test_a_chat_log_write_failure_does_not_break_an_otherwise_successful_turn(
        self, mock_send, mock_save
    ):
        mock_save.side_effect = runtime.database_service.DatabaseError("down")
        plan_state = _persisted_plan_state([_session("s1", "A", 0)])
        text_block = _FakeBlock("text", text="תשובה")
        mock_send.side_effect = [_FakeResponse("end_turn", [text_block])]

        chat_messages = []
        result = runtime.run_agent_turn(
            plan_state, chat_messages, "prompt", "שאלה", auth={"access_token": "at"}
        )

        assert result["reply"] == "תשובה"
        assert chat_messages[-1] == {"role": "assistant", "content": "תשובה"}

    @patch("study_agent_runtime.agent_service.send_message")
    def test_disabled_persistence_never_touches_the_database(self, mock_send):
        plan_state = _plan_state([_session(1, "A", 0)])
        text_block = _FakeBlock("text", text="תשובה")
        mock_send.side_effect = [_FakeResponse("end_turn", [text_block])]

        with patch("study_agent_runtime.database_service.save_chat_message") as mock_save:
            runtime.run_agent_turn(plan_state, [], "prompt", "שאלה")
            mock_save.assert_not_called()
