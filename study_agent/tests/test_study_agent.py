import uuid
from datetime import date, timedelta

from study_agent import (
    MIN_SESSION_MINUTES,
    build_study_plan,
    build_task_instruction,
    calculate_topic_weights,
    distribute_sessions_across_days,
    schedule_topics_by_weight,
    split_material,
)


def _minutes_by_date(sessions):
    totals = {}
    for session in sessions:
        totals[session["date"]] = totals.get(session["date"], 0) + session["minutes"]
    return totals


class TestSplitMaterial:
    def test_splits_on_commas(self):
        assert split_material("א, ב, ג") == ["א", "ב", "ג"]

    def test_splits_on_semicolons(self):
        assert split_material("א; ב; ג") == ["א", "ב", "ג"]

    def test_splits_on_line_breaks(self):
        assert split_material("א\nב\nג") == ["א", "ב", "ג"]

    def test_splits_on_a_mix_of_separators(self):
        assert split_material("א, ב; ג\nד") == ["א", "ב", "ג", "ד"]

    def test_trims_whitespace(self):
        assert split_material("  משוואות  ,  פונקציות  ") == ["משוואות", "פונקציות"]

    def test_removes_duplicates_case_insensitively(self):
        assert split_material("Functions, functions, FUNCTIONS") == ["Functions"]

    def test_removes_duplicates_with_extra_whitespace(self):
        assert split_material("משוואות, משוואות  ") == ["משוואות"]

    def test_empty_and_blank_input(self):
        assert split_material("") == []
        assert split_material("   ,  ; \n ") == []


class TestTopicWeights:
    def test_base_weight_is_one(self):
        weights = calculate_topic_weights(["א"], [], confidence=5)
        assert weights["א"] == 1

    def test_difficult_topic_gets_extra_weight(self):
        weights = calculate_topic_weights(["א", "ב"], ["א"], confidence=5)
        assert weights["א"] == 2
        assert weights["ב"] == 1

    def test_low_confidence_gets_extra_weight(self):
        weights = calculate_topic_weights(["א"], [], confidence=1)
        assert weights["א"] == 2

    def test_difficult_and_low_confidence_stack(self):
        weights = calculate_topic_weights(["א"], ["א"], confidence=1)
        assert weights["א"] == 3

    def test_difficult_matching_is_case_insensitive(self):
        weights = calculate_topic_weights(["Functions"], ["functions"], confidence=5)
        assert weights["Functions"] == 2

    def test_difficult_matching_ignores_extra_whitespace(self):
        weights = calculate_topic_weights(["משוואות"], ["  משוואות "], confidence=5)
        assert weights["משוואות"] == 2


class TestScheduleTopicsByWeight:
    def test_respects_total_session_count(self):
        weights = {"א": 1, "ב": 2}
        order = schedule_topics_by_weight(weights, num_sessions=6)
        assert len(order) == 6

    def test_each_topic_appears_proportionally_to_weight(self):
        weights = {"א": 1, "ב": 3}
        order = schedule_topics_by_weight(weights, num_sessions=4)
        assert order.count("א") == 1
        assert order.count("ב") == 3

    def test_spreads_topics_rather_than_clustering(self):
        weights = {"א": 1, "ב": 1}
        order = schedule_topics_by_weight(weights, num_sessions=4)
        assert all(order[i] != order[i + 1] for i in range(len(order) - 1))


class TestDistributeSessionsAcrossDays:
    def test_even_distribution(self):
        buckets = distribute_sessions_across_days(["א", "ב", "ג", "ד"], study_days=2)
        assert [len(b) for b in buckets] == [2, 2]

    def test_uneven_distribution_frontloads_remainder(self):
        buckets = distribute_sessions_across_days(["א", "ב", "ג"], study_days=2)
        assert [len(b) for b in buckets] == [2, 1]


class TestDailyMinuteAllocation:
    def test_all_minutes_are_allocated_no_loss_from_integer_division(self):
        exam_date = date.today() + timedelta(days=8)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="א, ב, ג",
            daily_minutes=47,
            difficult_topics=[],
            confidence=3,
        )
        for study_date, total_minutes in _minutes_by_date(sessions).items():
            if study_date != exam_date - timedelta(days=1):
                assert total_minutes == 47

    def test_sessions_are_not_unrealistically_short(self):
        exam_date = date.today() + timedelta(days=10)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="א, ב, ג, ד, ה, ו, ז, ח",
            daily_minutes=15,
            difficult_topics=[],
            confidence=1,
        )
        for session in sessions:
            assert session["minutes"] >= MIN_SESSION_MINUTES


class TestOneDayExamScenario:
    def test_exam_tomorrow_produces_a_single_consolidated_day(self):
        exam_date = date.today() + timedelta(days=1)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="א, ב",
            daily_minutes=45,
            difficult_topics=[],
            confidence=3,
        )
        dates = {session["date"] for session in sessions}
        assert dates == {date.today()}
        assert sum(session["minutes"] for session in sessions) == 45

    def test_exam_today_or_past_returns_no_plan(self):
        assert build_study_plan(date.today(), "א", 45, [], 3) == []


class TestMultipleStudyTopics:
    def test_plan_covers_every_topic_at_least_once(self):
        exam_date = date.today() + timedelta(days=6)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="משוואות, פונקציות, אחוזים",
            daily_minutes=60,
            difficult_topics=[],
            confidence=3,
        )
        covered = {s["topic"] for s in sessions if s["topic"] != "חזרה מסכמת"}
        assert covered == {"משוואות", "פונקציות", "אחוזים"}

    def test_every_session_has_a_session_type(self):
        exam_date = date.today() + timedelta(days=6)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="משוואות, פונקציות, אחוזים",
            daily_minutes=60,
            difficult_topics=[],
            confidence=3,
        )
        valid_types = {"learn", "practice", "review", "quiz", "mock_exam"}
        for session in sessions:
            assert session["session_type"] in valid_types

    def test_every_session_has_a_unique_id(self):
        exam_date = date.today() + timedelta(days=6)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="משוואות, פונקציות, אחוזים",
            daily_minutes=60,
            difficult_topics=[],
            confidence=3,
        )
        ids = [s["session_id"] for s in sessions]
        assert len(ids) == len(set(ids))

    def test_every_session_id_is_a_stable_uuid_not_a_list_index(self):
        exam_date = date.today() + timedelta(days=6)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="משוואות, פונקציות, אחוזים",
            daily_minutes=60,
            difficult_topics=[],
            confidence=3,
        )
        for session in sessions:
            assert uuid.UUID(session["session_id"])


class TestDifficultTopicPrioritization:
    def test_difficult_topic_gets_more_sessions_than_easy_topic(self):
        exam_date = date.today() + timedelta(days=10)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="משוואות, פונקציות",
            daily_minutes=60,
            difficult_topics=["משוואות"],
            confidence=5,
        )
        session_count = {"משוואות": 0, "פונקציות": 0}
        for session in sessions:
            if session["topic"] in session_count:
                session_count[session["topic"]] += 1

        assert session_count["משוואות"] > session_count["פונקציות"]

    def test_first_appearance_of_difficult_topic_is_learn(self):
        exam_date = date.today() + timedelta(days=10)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="משוואות",
            daily_minutes=45,
            difficult_topics=["משוואות"],
            confidence=3,
        )
        first_session = min(sessions, key=lambda s: (s["date"], s["session_id"]))
        assert first_session["session_type"] == "learn"

    def test_repeated_topic_moves_from_practice_to_quiz(self):
        exam_date = date.today() + timedelta(days=10)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="משוואות",
            daily_minutes=45,
            difficult_topics=["משוואות"],
            confidence=1,
        )
        ordered = sorted(
            (s for s in sessions if s["topic"] == "משוואות"),
            key=lambda s: (s["date"], s["session_id"]),
        )
        types_in_order = [s["session_type"] for s in ordered]
        assert types_in_order[0] == "learn"
        if len(types_in_order) > 1:
            assert types_in_order[1] == "practice"
        if len(types_in_order) > 2:
            assert all(t == "quiz" for t in types_in_order[2:])


class TestTaskInstructions:
    def test_every_session_type_has_a_distinct_instruction(self):
        instructions = {
            session_type: build_task_instruction("משוואות", session_type)
            for session_type in ("learn", "review", "practice", "quiz", "mock_exam")
        }
        assert len(set(instructions.values())) == len(instructions)
        for text in instructions.values():
            assert text.strip()

    def test_quiz_instruction_asks_for_unassisted_self_test(self):
        text = build_task_instruction("משוואות", "quiz")
        assert "בוחן עצמי" in text
        assert "בלי עזרה" in text

    def test_learn_instruction_mentions_explanation_and_basic_examples(self):
        text = build_task_instruction("משוואות", "learn")
        assert "ההסבר" in text
        assert "בסיסי" in text

    def test_unknown_session_type_falls_back_to_review(self):
        assert build_task_instruction("משוואות", "unknown") == build_task_instruction(
            "משוואות", "review"
        )


class TestProgressFields:
    def test_every_regular_session_starts_uncompleted_with_no_feedback(self):
        exam_date = date.today() + timedelta(days=6)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="משוואות, פונקציות",
            daily_minutes=45,
            difficult_topics=[],
            confidence=3,
        )
        for session in sessions:
            assert session["completed"] is False
            assert session["skipped"] is False
            assert session["feedback"] is None
            assert session["last_updated"] is None

    def test_final_review_session_also_has_progress_fields(self):
        exam_date = date.today() + timedelta(days=6)
        sessions = build_study_plan(
            exam_date=exam_date,
            material="משוואות",
            daily_minutes=45,
            difficult_topics=[],
            confidence=3,
        )
        final_session = max(sessions, key=lambda s: s["date"])
        assert final_session["session_type"] == "mock_exam"
        assert final_session["completed"] is False
        assert final_session["skipped"] is False
        assert final_session["feedback"] is None
