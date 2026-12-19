from datetime import date

from app.formatting import (
    build_help_text,
    format_group_brief,
    format_parse_error,
    format_saved_workout,
    format_weight_ru,
)
from app.parser import WorkoutParseError, parse_workout


def test_format_weight_ru() -> None:
    assert format_weight_ru(80) == "80"
    assert format_weight_ru("80.00") == "80"
    assert format_weight_ru("82.50") == "82,5"
    assert format_weight_ru("82.55") == "82,55"
    assert format_weight_ru("0.5") == "0,5"


def test_format_group_brief() -> None:
    assert format_group_brief(80, 1, 6) == "80 кг × 1 подх. × 6 повт."
    assert format_group_brief("82.5", 3, 5) == "82,5 кг × 3 подх. × 5 повт."


def test_format_saved_workout() -> None:
    parsed = parse_workout("Жим лёжа 80 на 1 на 6, затем 90 на 2 по 3\nПриседания 100x5x5")
    text = format_saved_workout(parsed, date(2026, 12, 16), web_url="http://localhost:8000")
    assert "✅ Тренировка сохранена на 16.12.2026" in text
    assert "Жим лёжа\n  • 80 кг × 1 подх. × 6 повт.\n  • 90 кг × 2 подх. × 3 повт." in text
    assert "Приседания\n  • 100 кг × 5 подх. × 5 повт." in text
    assert "Итого: 2 упражнения · 8 подходов · 3 520 кг" in text
    assert "🌐 Дневник: http://localhost:8000" in text


def test_format_saved_workout_without_web_url() -> None:
    parsed = parse_workout("Приседания 100x5")
    text = format_saved_workout(parsed, date(2026, 12, 1))
    assert "🌐" not in text
    assert "Итого: 1 упражнение · 1 подход · 500 кг" in text


def test_format_saved_workout_plural_forms() -> None:
    parsed = parse_workout("Жим лёжа 80x6x3\nПриседания 100x5x2\nТяга 120x3x4\nТяга2 90x4x5")
    text = format_saved_workout(parsed, date(2026, 12, 1))
    assert "Итого: 4 упражнения" in text
    assert "· 14 подходов ·" in text


def test_format_parse_error_mentions_example() -> None:
    text = format_parse_error(WorkoutParseError("Тестовая ошибка"))
    assert "Тестовая ошибка" in text
    assert "80 на 1 на 6" in text
    assert "/help" in text


def test_help_text_contains_examples_and_web_link() -> None:
    text = build_help_text(web_url="https://example.test")
    assert "80 на 1 на 6" in text
    assert "90 на 2 по 3" in text
    assert "80x6x3" in text
    assert "https://example.test" in text
    assert "жым лежа" in text
    assert "Подход" in build_help_text()


def test_format_saved_workout_accepts_canonicalized_workout_out() -> None:
    from datetime import datetime, timezone

    from app.schemas import ExerciseOut, SetGroupOut, WorkoutOut

    workout = WorkoutOut(
        id=1,
        performed_on=date(2026, 12, 16),
        source="text",
        raw_text="Жым лежа 80x6x2 / Жим штанги лёжа 85,5 на 2 по 5",
        created_at=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
        exercises=[
            ExerciseOut(
                id=10,
                name="Жим лёжа",
                original_name="Жым лежа",
                canonical_exercise_id=7,
                groups=[
                    SetGroupOut(weight_kg=80.0, sets=2, reps=6, volume_kg=960.0),
                    SetGroupOut(weight_kg=85.5, sets=2, reps=5, volume_kg=855.0),
                ],
                total_sets=4,
                total_reps=22,
                total_volume_kg=1815.0,
                max_weight_kg=85.5,
            )
        ],
        total_sets=4,
        total_volume_kg=1815.0,
    )
    text = format_saved_workout(workout, date(2026, 12, 16))
    assert "Жим лёжа\n  • 80 кг × 2 подх. × 6 повт.\n  • 85,5 кг × 2 подх. × 5 повт." in text
    assert "Итого: 1 упражнение · 4 подхода · 1 815 кг" in text


def test_format_group_brief_bodyweight() -> None:
    assert format_group_brief(0, 3, 10) == "3 подх. × 10 повт. (свой вес)"
    assert format_group_brief("0.00", 4, 8) == "4 подх. × 8 повт. (свой вес)"


def test_format_volleyball_marker() -> None:
    from app.message_parser import parse_message

    parsed = parse_message("Волейбол 2 часа", today=date(2026, 12, 19)).workouts[0].parsed
    text = format_saved_workout(parsed, date(2026, 12, 19), web_url="http://localhost:8000")
    assert text.startswith("✅ Волейбол отмечен на 19.12.2026")
    assert "🏐 Волейбол" in text
    assert "💬 2 часа" in text
    assert "🌐 Дневник: http://localhost:8000" in text
    assert "Итого" not in text


def test_format_gym_and_bodyweight_markers() -> None:
    from app.message_parser import parse_message

    gym = parse_message("Зал, спина", today=date(2026, 12, 19)).workouts[0].parsed
    text = format_saved_workout(gym, date(2026, 12, 19))
    assert text.startswith("✅ Тренировка в зале отмечена на 19.12.2026")
    assert "🏋️ Зал" in text
    assert "💬 спина" in text

    bw = parse_message("С собственным весом", today=date(2026, 12, 19)).workouts[0].parsed
    text = format_saved_workout(bw, date(2026, 12, 19))
    assert text.startswith("✅ Тренировка с собственным весом отмечена на 19.12.2026")
    assert "🤸 Свой вес" in text


def test_format_bodyweight_workout_with_exercises() -> None:
    from app.message_parser import parse_message

    parsed = (
        parse_message("С собственным весом: подтягивания 3x10, отжимания 3x15", today=date(2026, 12, 19))
        .workouts[0]
        .parsed
    )
    text = format_saved_workout(parsed, date(2026, 12, 19))
    assert "✅ Тренировка сохранена на 19.12.2026" in text
    assert "🤸 С собственным весом" in text
    assert "Подтягивания\n  • 3 подх. × 10 повт. (свой вес)" in text
    assert "Отжимания\n  • 3 подх. × 15 повт. (свой вес)" in text
    assert "Итого: 2 упражнения · 6 подходов · свой вес" in text
    assert "0 кг" not in text


def test_format_mixed_workout_counts_kg_only_for_weighted() -> None:
    from app.message_parser import parse_message

    parsed = (
        parse_message("Зал: жим лёжа 80x6x3, подтягивания 3x10", today=date(2026, 12, 19))
        .workouts[0]
        .parsed
    )
    text = format_saved_workout(parsed, date(2026, 12, 19))
    assert "🏋️ Зал" in text
    assert "Жим лёжа\n  • 80 кг × 3 подх. × 6 повт." in text
    assert "Подтягивания\n  • 3 подх. × 10 повт. (свой вес)" in text
    assert "Итого: 2 упражнения · 6 подходов · 1 440 кг" in text


def test_format_header_override_for_updates() -> None:
    parsed = parse_workout("Приседания 100x5")
    text = format_saved_workout(
        parsed,
        date(2026, 12, 19),
        header="✏️ Тренировка обновлена",
    )
    assert text.startswith("✏️ Тренировка обновлена\n")


def test_format_unknown_message_and_undo() -> None:
    from app.formatting import format_undo_result, format_unknown_message

    text = format_unknown_message(["Не понял фрагмент «абракадабра»"])
    assert "абракадабра" in text
    assert "Волейбол" in text
    assert "С собственным весом" in text
    assert "/help" in text
    assert format_unknown_message().startswith("🤔")

    undo = format_undo_result("volleyball", date(2026, 12, 19), has_exercises=False, note="2 часа")
    assert "Волейбол" in undo
    assert "2 часа" in undo
    assert "19.12.2026" in undo
    undo_gym = format_undo_result("gym", date(2026, 12, 19), has_exercises=True, note=None)
    assert "Зал" in undo_gym


def test_help_text_mentions_kinds_and_commands() -> None:
    text = build_help_text()
    for needle in (
        "Волейбол",
        "С собственным весом",
        "Зал",
        "подтягивания 3x10",
        "/volleyball",
        "/gym",
        "/bodyweight",
        "/undo",
        "исправьте его в Telegram",
    ):
        assert needle in text, needle


def test_help_text_mentions_backdating() -> None:
    text = build_help_text()
    assert "задним числом" in text
    assert "3 дня назад" in text
    assert "2025-12-15" in text
    assert "будущие даты не принимаются" in text
