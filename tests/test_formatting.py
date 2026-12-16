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
