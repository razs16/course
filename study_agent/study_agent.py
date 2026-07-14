import re
import uuid
from datetime import date, timedelta

# Below this, a session feels rushed rather than useful - days that would
# otherwise be split into more, shorter sessions get merged instead.
MIN_SESSION_MINUTES = 10

_SPLIT_PATTERN = re.compile(r"[,;\n]+")

_TASK_INSTRUCTIONS = {
    "learn": (
        "ללמוד את החומר בנושא {topic}: לעבור על ההסבר ולפתור כמה "
        "תרגילים בסיסיים להבנה ראשונית."
    ),
    "review": (
        "לעשות חזרה על נושא {topic}: לסכם בקצרה את העיקר ולפתור "
        "כמה תרגילים להטמעה."
    ),
    "practice": (
        "לתרגל שאלות בנושא {topic} ברמת קושי עולה, ולשים לב לנקודות "
        "שדורשות תשומת לב נוספת."
    ),
    "quiz": (
        "לבצע בוחן עצמי קצר בנושא {topic} בלי עזרה, ואז לבדוק את "
        "התשובות ולסמן טעויות."
    ),
    "mock_exam": (
        "לפתור סימולציה קצרה שמדמה את המבחן ולעבור על טעויות "
        "מתרגולים קודמים."
    ),
}


def _normalize(text: str) -> str:
    """Collapses internal whitespace and trims the ends."""

    return " ".join(text.strip().split())


def split_material(material: str) -> list[str]:
    """
    Splits free-text material into a clean list of topics.

    Accepts commas, semicolons, and line breaks as separators (in any mix),
    trims whitespace, and drops case-insensitive duplicates while keeping
    the first-seen spelling for display.
    """

    if not material:
        return []

    seen = set()
    topics = []

    for raw_topic in _SPLIT_PATTERN.split(material):
        topic = _normalize(raw_topic)

        if not topic:
            continue

        key = topic.casefold()

        if key in seen:
            continue

        seen.add(key)
        topics.append(topic)

    return topics


def calculate_days_left(exam_date: date) -> int:
    """
    מחשבת כמה ימים נשארו מהיום עד המבחן.
    """

    today = date.today()
    days_left = (exam_date - today).days

    return days_left


def _is_difficult(topic: str, difficult_topics: list[str]) -> bool:
    """
    Matches a topic against the difficult-topics list regardless of casing
    or incidental whitespace differences.
    """

    difficult_keys = {_normalize(t).casefold() for t in difficult_topics}
    return _normalize(topic).casefold() in difficult_keys


def build_task_instruction(topic: str, session_type: str) -> str:
    """
    Returns the Hebrew task instruction for a session, tailored to its
    pedagogical focus (session_type). Falls back to the "review" phrasing
    for an unrecognized type rather than raising.
    """

    template = _TASK_INSTRUCTIONS.get(session_type, _TASK_INSTRUCTIONS["review"])
    return template.format(topic=topic)


def calculate_topic_weights(
    topics: list[str],
    difficult_topics: list[str],
    confidence: int
) -> dict[str, int]:
    """
    נותנת לכל נושא ציון חשיבות (1-3) לפי:
    האם הוא סומן כקשה והאם רמת הביטחון נמוכה.

    ציון גבוה יותר אומר שהנושא יקבל יותר מפגשי לימוד,
    אבל כל נושא מקבל לפחות מפגש אחד.
    """

    weights = {}

    for topic in topics:
        weight = 1

        if _is_difficult(topic, difficult_topics):
            weight += 1

        if confidence <= 2:
            weight += 1

        weights[topic] = weight

    return weights


def schedule_topics_by_weight(
    topic_weights: dict[str, int],
    num_sessions: int
) -> list[str]:
    """
    בונה סדר מפגשים לפי אלגוריתם Smooth Weighted Round-Robin.

    לאורך מחזור מלא (שאורכו סכום המשקלים), כל נושא מופיע
    בדיוק לפי מספר הפעמים שהמשקל שלו קובע - אבל מפוזר,
    ולא מקובץ ברצף.
    """

    total_weight = sum(topic_weights.values())
    current_weights = {topic: 0 for topic in topic_weights}
    order = []

    for _ in range(num_sessions):
        for topic, weight in topic_weights.items():
            current_weights[topic] += weight

        selected_topic = max(current_weights, key=current_weights.get)
        current_weights[selected_topic] -= total_weight
        order.append(selected_topic)

    return order


def distribute_sessions_across_days(
    ordered_topics: list[str],
    study_days: int
) -> list[list[str]]:
    """
    מחלקת את רשימת המפגשים בין ימי הלימוד בצורה הכי שווה שאפשר,
    כך שאף יום לא עמוס משמעותית יותר מיום אחר.
    """

    total_sessions = len(ordered_topics)
    sessions_per_day, remainder = divmod(total_sessions, study_days)

    day_buckets = []
    index = 0

    for day_number in range(study_days):
        sessions_today = sessions_per_day

        if day_number < remainder:
            sessions_today += 1

        day_buckets.append(ordered_topics[index:index + sessions_today])
        index += sessions_today

    return day_buckets


def _session_type_for_occurrence(prior_occurrences: int, is_difficult: bool) -> str:
    """
    Decides a session's pedagogical focus from how many times its topic has
    already appeared earlier in the plan:
    - never before        -> first exposure: learn (if difficult) or review
    - once before         -> practice
    - twice or more before -> self-test via a quiz
    """

    if prior_occurrences == 0:
        return "learn" if is_difficult else "review"

    if prior_occurrences == 1:
        return "practice"

    return "quiz"


def build_day_sessions(
    day_topics: list[str],
    daily_minutes: int,
    difficult_topics: list[str],
    topic_occurrences: dict[str, int]
) -> list[dict]:
    """
    בונה את רשימת מפגשי הלמידה של יום בודד.

    מחלקת את הדקות היומיות בין הנושאים של אותו יום כך שכל הדקות
    מנוצלות (ללא אובדן מחילוק שלם), ומאחדת נושא שמופיע פעמיים
    לאותו יום למפגש אחד עם דקות מצטברות.

    topic_occurrences עוקב אחרי כמה פעמים כל נושא הופיע בימים קודמים
    בתוכנית (מעודכן במקום), כדי לקבוע את סוג המפגש (session_type).
    """

    if not day_topics:
        return []

    total_slots = len(day_topics)
    base_minutes, remainder = divmod(daily_minutes, total_slots)

    # Distribute the leftover minutes one at a time across the day's slots,
    # then regroup by topic - this way the total always adds up to
    # daily_minutes exactly, no matter how the slots are grouped.
    per_slot_minutes = [
        base_minutes + (1 if slot_index < remainder else 0)
        for slot_index in range(total_slots)
    ]

    unique_topics = list(dict.fromkeys(day_topics))
    minutes_by_topic = {topic: 0 for topic in unique_topics}
    occurrences_today = {topic: 0 for topic in unique_topics}

    for slot_index, topic in enumerate(day_topics):
        minutes_by_topic[topic] += per_slot_minutes[slot_index]
        occurrences_today[topic] += 1

    sessions = []

    for topic in unique_topics:
        is_difficult = _is_difficult(topic, difficult_topics)
        prior_occurrences = topic_occurrences.get(topic, 0)
        session_type = _session_type_for_occurrence(prior_occurrences, is_difficult)
        topic_occurrences[topic] = prior_occurrences + occurrences_today[topic]

        sessions.append({
            "topic": topic,
            "minutes": minutes_by_topic[topic],
            "task": build_task_instruction(topic, session_type),
            "session_type": session_type,
            "completed": False,
            "feedback": None,
        })

    return sessions


def build_study_plan(
    exam_date: date,
    material: str,
    daily_minutes: int,
    difficult_topics: list[str],
    confidence: int
) -> list[dict]:
    """
    בונה תוכנית למידה לפי:
    תאריך המבחן, החומר למבחן, כמות הדקות היומית,
    הנושאים הקשים ורמת הביטחון של התלמיד.

    difficult_topics היא כבר רשימה נקייה (למשל מ-multiselect שמוגבל
    לנושאים שהוזנו ב-material) - הפונקציה לא מפרקת אותה בעצמה.
    """

    topics = split_material(material)

    # הגנה במקרה שלא הוזנו נושאים תקינים
    if not topics:
        return []

    days_left = calculate_days_left(exam_date)

    # אם המבחן היום או כבר עבר
    if days_left <= 0:
        return []

    # משאירים את היום האחרון לחזרה מסכמת
    study_days = max(days_left - 1, 1)

    topic_weights = calculate_topic_weights(topics, difficult_topics, confidence)
    total_weight = sum(topic_weights.values())

    # לפחות מפגש אחד ליום, גם אם סכום המשקלים נמוך מכמות הימים
    num_sessions = max(study_days, total_weight)

    # אבל לא יותר ממה שהדקות היומיות מאפשרות בלי ליצור מפגשים קצרים מדי
    max_sessions_per_day = max(1, daily_minutes // MIN_SESSION_MINUTES)
    num_sessions = min(num_sessions, study_days * max_sessions_per_day)

    ordered_topics = schedule_topics_by_weight(topic_weights, num_sessions)
    day_buckets = distribute_sessions_across_days(ordered_topics, study_days)

    # The plan is a flat list of session records (each stamped with its own
    # date and a stable session_id) rather than a day-grouped structure -
    # this is what lets the agent later reference, move, or add individual
    # sessions by id without caring which "day bucket" they came from.
    sessions: list[dict] = []
    topic_occurrences: dict[str, int] = {}

    for day_number, day_topics in enumerate(day_buckets):
        study_date = date.today() + timedelta(days=day_number)
        day_sessions = build_day_sessions(day_topics, daily_minutes, difficult_topics, topic_occurrences)

        for session in day_sessions:
            session["session_id"] = str(uuid.uuid4())
            session["date"] = study_date
            session["skipped"] = False
            session["last_updated"] = None
            sessions.append(session)

    # מוסיפים יום חזרה רק כאשר יש יותר מיום אחד עד המבחן
    if days_left > 1:
        sessions.append({
            "session_id": str(uuid.uuid4()),
            "topic": "חזרה מסכמת",
            "date": exam_date - timedelta(days=1),
            "minutes": daily_minutes,
            "task": build_task_instruction("חזרה מסכמת", "mock_exam"),
            "session_type": "mock_exam",
            "completed": False,
            "skipped": False,
            "feedback": None,
            "last_updated": None,
        })

    return sessions

