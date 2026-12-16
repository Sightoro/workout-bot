from decimal import Decimal

import pytest

from app.parser import (
    ParsedWorkout,
    WorkoutParseError,
    normalize_text,
    parse_workout,
)


def groups(result: ParsedWorkout) -> list[tuple[str, list[tuple[str, int, int]]]]:
    return [
        (
            exercise.name,
            [(str(group.weight_kg), group.sets, group.reps) for group in exercise.groups],
        )
        for exercise in result.exercises
    ]


def test_single_group_compact_formats() -> None:
    cases = {
        "Жим лёжа 80x6": [("Жим лёжа", [("80.00", 1, 6)])],
        "Жим лёжа 80х6": [("Жим лёжа", [("80.00", 1, 6)])],
        "Жим лёжа 80*6": [("Жим лёжа", [("80.00", 1, 6)])],
        "Жим лёжа 80×6": [("Жим лёжа", [("80.00", 1, 6)])],
        "Жим лёжа 80/6": [("Жим лёжа", [("80.00", 1, 6)])],
        "Жим лёжа 80 x 6": [("Жим лёжа", [("80.00", 1, 6)])],
        "Жим лёжа 80 кг x 6": [("Жим лёжа", [("80.00", 1, 6)])],
        "Жим лёжа 80кг x 6 раз": [("Жим лёжа", [("80.00", 1, 6)])],
    }
    for text, expected in cases.items():
        assert groups(parse_workout(text)) == expected, text


def test_weight_reps_sets_classic_notation() -> None:
    for text in (
        "Жим лёжа 80x6x3",
        "Жим лёжа 80х6х3",
        "Жим лёжа 80X6X3",
        "Жим лёжа 80*6*3",
        "Жим лёжа 80×6×3",
        "Жим лёжа 80/6/3",
        "Жим лёжа 80 x 6 x 3",
        "Жим лёжа 80 кг × 6 × 3",
        "Жим лёжа 80 кг x 6 x 3",
        "Жим лёжа 80x6 по 3",
        "Жим лёжа 80x6 на 3 подхода",
        "Жим лёжа 80x6 3 подхода",
    ):
        result = parse_workout(text)
        assert groups(result) == [("Жим лёжа", [("80.00", 3, 6)])], text


def test_user_examples_sets_then_reps() -> None:
    """Ключевой пример из ТЗ: 80 на 1 на 6, затем 90 на 2 по 3."""

    result = parse_workout("Жим лёжа 80 на 1 на 6 и затем 90 на 2 по 3")
    assert groups(result) == [("Жим лёжа", [("80.00", 1, 6), ("90.00", 2, 3)])]


def test_preposition_variants() -> None:
    cases = {
        "Жим лёжа 80 на 1 на 6": ("80.00", 1, 6),
        "Жим лёжа 80 на 1 по 6": ("80.00", 1, 6),
        "Жим лёжа 80 на 2 по 3": ("80.00", 2, 3),
        "Жим лёжа 80 кг на 1 на 6": ("80.00", 1, 6),
        "Жим лёжа 80 на 1 на 6 повторений": ("80.00", 1, 6),
        "Жим лёжа 80 на 1 подход по 6 повторений": ("80.00", 1, 6),
        "Жим лёжа 80 на 3 подхода по 6": ("80.00", 3, 6),
        "Жим лёжа 80 на 3 подхода по 6 повторений": ("80.00", 3, 6),
        "Жим лёжа 80 на 3 подхода 6 повторений": ("80.00", 3, 6),
        "Жим лёжа 80 на 6": ("80.00", 1, 6),
        "Жим лёжа 80 на 6 раз": ("80.00", 1, 6),
        "Жим лёжа 80 по 6": ("80.00", 1, 6),
        "Жим лёжа 80 по 6 повторений": ("80.00", 1, 6),
    }
    for text, expected in cases.items():
        assert groups(parse_workout(text)) == [("Жим лёжа", [expected])], text


def test_weight_followed_by_spaced_sets_and_reps() -> None:
    for text in (
        "Жим лёжа 80 3x6",
        "Жим лёжа 80 3х6",
        "Жим лёжа 80 3 x 6",
        "Жим лёжа 80 кг 3х6",
        "Жим лёжа 80 на 3x6",
        "Жим лёжа 80 3 подхода x 6",
        "Жим лёжа 80 3 подхода x 6 повторений",
        "Жим лёжа 80 3 6",
        "Жим лёжа 80 кг 3 6",
    ):
        assert groups(parse_workout(text)) == [("Жим лёжа", [("80.00", 3, 6)])], text


def test_labeled_formats() -> None:
    cases = {
        "Жим лёжа 80 кг 6 повторений 3 подхода": ("80.00", 3, 6),
        "Жим лёжа 80 кг 3 подхода по 6 повторений": ("80.00", 3, 6),
        "Жим лёжа 80 кг 6 повторений, 3 подхода": ("80.00", 3, 6),
        "Жим лёжа 80 кг 6 повторений, по 3 подхода": ("80.00", 3, 6),
        "Жим лёжа 80 кг 3 подхода, по 6 повторений": ("80.00", 3, 6),
        "Жим лёжа 80 кг 3 подхода, 6 повторений": ("80.00", 3, 6),
        "Жим лёжа 80 кг 6 раз 3 подхода": ("80.00", 3, 6),
        "Жим лёжа 80 кг 3 подхода по 6 раз": ("80.00", 3, 6),
        "Жим лёжа 80 кг на 3 подхода по 6 раз": ("80.00", 3, 6),
        "Жим лёжа 80 3 подхода по 6": ("80.00", 3, 6),
        "Жим лёжа 80 3 подхода 6 раз": ("80.00", 3, 6),
        "Жим лёжа 80 6 раз 3 подхода": ("80.00", 3, 6),
        "Жим лёжа 80кг 6повторений 3подхода": ("80.00", 3, 6),
        "Жим лёжа 80 kg 6 reps 3 sets": ("80.00", 3, 6),
    }
    for text, expected in cases.items():
        assert groups(parse_workout(text)) == [("Жим лёжа", [expected])], text


def test_labeled_single_set_formats() -> None:
    for text in (
        "Жим лёжа 80 кг 6 повторений",
        "Жим лёжа 80 кг 6 раз",
        "Жим лёжа 80 6 повторений",
        "Жим лёжа 80 6 раз",
        "Жим лёжа 6 повторений 80 кг",
        "Жим лёжа 6 повторений, 80 кг",
    ):
        assert groups(parse_workout(text)) == [("Жим лёжа", [("80.00", 1, 6)])], text


def test_weight_at_end() -> None:
    for text in (
        "Жим лёжа 3 подхода по 6 повторений с весом 80 кг",
        "Жим лёжа 3 подхода по 6 повторений 80 кг",
        "Жим лёжа 3 подхода по 6 повторений на 80 кг",
        "Жим лёжа 3 подхода по 6 повторений с 80 кг",
        "Жим лёжа 3 подхода по 6 повторений вес 80 кг",
        "Жим лёжа 3 подхода по 6 повторений, с весом 80 кг",
        "Жим лёжа 3 подхода по 6 повторений, 80 кг",
        "Жим лёжа 3 подхода по 6 80",
        "Жим лёжа 3 подхода по 6 повторений 80",
        "Жим лёжа 3х6 с весом 80 кг",
        "Жим лёжа 3x6 80 кг",
        "Жим лёжа 6 повторений 3 подхода 80 кг",
        "Жим лёжа 6 повторений 3 подхода, 80 кг",
    ):
        assert groups(parse_workout(text)) == [("Жим лёжа", [("80.00", 3, 6)])], text


def test_decimals_and_units() -> None:
    assert groups(parse_workout("Жим лёжа 82,5x5x3")) == [("Жим лёжа", [("82.50", 3, 5)])]
    assert groups(parse_workout("Жим лёжа 82.5 кг на 5 по 3")) == [("Жим лёжа", [("82.50", 5, 3)])]
    assert groups(parse_workout("Жим лёжа 82,5 кг 3 подхода по 5 повторений")) == [
        ("Жим лёжа", [("82.50", 3, 5)])
    ]


def test_multiple_groups_and_exercises_line_by_line() -> None:
    text = """
    Жим лёжа:
        80 кг x 6 x 2
        85 кг x 5 x 2

    Приседания
        100 на 5 по 5
    """
    assert groups(parse_workout(text)) == [
        ("Жим лёжа", [("80.00", 2, 6), ("85.00", 2, 5)]),
        ("Приседания", [("100.00", 5, 5)]),
    ]


def test_blank_lines_tabs_and_extra_spaces() -> None:
    text = "\t  Жим   лёжа : \t 80  кг  ×  6  ×  3  \r\n\r\n"
    assert groups(parse_workout(text)) == [("Жим лёжа", [("80.00", 3, 6)])]


def test_inline_voice_style_text_without_newlines() -> None:
    text = (
        "жим лежа 80 на 1 на 6 и затем 90 на 2 по 3 "
        "приседания 100 на 5 по 5"
    )
    assert groups(parse_workout(text)) == [
        ("Жим лежа", [("80.00", 1, 6), ("90.00", 2, 3)]),
        ("Приседания", [("100.00", 5, 5)]),
    ]


def test_voice_style_with_number_words() -> None:
    text = (
        "жим лежа восемьдесят на один на шесть затем "
        "девяносто на два по три приседания сто на пять по пять"
    )
    assert groups(parse_workout(text)) == [
        ("Жим лежа", [("80.00", 1, 6), ("90.00", 2, 3)]),
        ("Приседания", [("100.00", 5, 5)]),
    ]


def test_voice_style_with_connectors_and_trailing_exercise_names() -> None:
    text = "Жим лёжа 80x6x3, затем 90x5x2, потом приседания 100x5x5"
    assert groups(parse_workout(text)) == [
        ("Жим лёжа", [("80.00", 3, 6), ("90.00", 2, 5)]),
        ("Приседания", [("100.00", 5, 5)]),
    ]


def test_repeated_exercise_in_one_workout_is_merged() -> None:
    text = "Жим лёжа 80x6\nПриседания 100x5\nжим лёжа 90x4"
    result = parse_workout(text)
    assert groups(result) == [
        ("Жим лёжа", [("80.00", 1, 6), ("90.00", 1, 4)]),
        ("Приседания", [("100.00", 1, 5)]),
    ]


def test_repeated_exercise_merge_is_case_and_yo_insensitive() -> None:
    text = "Жим лёжа 80x6\nжим лежа 90x4"
    result = parse_workout(text)
    assert groups(result) == [("Жим лёжа", [("80.00", 1, 6), ("90.00", 1, 4)])]


def test_numbered_and_bulleted_lists_and_fillers() -> None:
    text = "1. Сегодня жим лёжа 80x6\n2) Приседания 100x5\n- Становая тяга 120x3"
    assert groups(parse_workout(text)) == [
        ("Жим лёжа", [("80.00", 1, 6)]),
        ("Приседания", [("100.00", 1, 5)]),
        ("Становая тяга", [("120.00", 1, 3)]),
    ]


def test_exercise_names_with_prepositions_and_numbers_are_preserved() -> None:
    assert groups(parse_workout("Жим одной рукой 20x10")) == [
        ("Жим одной рукой", [("20.00", 1, 10)])
    ]
    assert groups(parse_workout("Подъем на бицепс 30 на 1 на 10, 35 на 2 по 8")) == [
        ("Подъем на бицепс", [("30.00", 1, 10), ("35.00", 2, 8)])
    ]
    assert groups(parse_workout("Разводка гантелей лёжа 15 на 2 по 12")) == [
        ("Разводка гантелей лёжа", [("15.00", 2, 12)])
    ]


def test_all_supported_separators() -> None:
    assert groups(parse_workout("Жим лёжа 80x6; приседания 100x5; становая 120x3")) == [
        ("Жим лёжа", [("80.00", 1, 6)]),
        ("Приседания", [("100.00", 1, 5)]),
        ("Становая", [("120.00", 1, 3)]),
    ]
    assert groups(parse_workout("Жим лёжа 80x6. Приседания 100x5.")) == [
        ("Жим лёжа", [("80.00", 1, 6)]),
        ("Приседания", [("100.00", 1, 5)]),
    ]
    assert groups(parse_workout("Жим лёжа 80x6, 90x4, 95x3")) == [
        ("Жим лёжа", [("80.00", 1, 6), ("90.00", 1, 4), ("95.00", 1, 3)])
    ]


def test_punctuation_parentheses_and_dashes_inside_blocks() -> None:
    cases = [
        "Жим лёжа — 80 кг — 3 подхода по 6 повторений",
        "Жим лёжа 80 кг: 3 подхода по 6 повторений",
        "Жим лёжа 80 кг - 3х6",
        "Жим лёжа 80 кг, 3х6",
        "Жим лёжа (80 кг 3 подхода по 6 повторений)",
        "Жим лёжа 80 кг (3 подхода по 6 повторений)",
        "Жим лёжа 80x6 (3 подхода)",
        "Жим лёжа 80x6, 3 подхода",
        "Жим лёжа 80x6 — 3 подхода",
        "Жим лёжа 80 на 6, 3 подхода",
        "Жим лёжа 80 на 6 (3 подхода)",
        "Жим лёжа 80 на 6 3 подхода",
        "Жим лёжа 3 подхода по 6 повторений — 80 кг",
        "Жим лёжа 6 повторений, 3 подхода — 80 кг",
    ]
    for text in cases:
        assert groups(parse_workout(text)) == [("Жим лёжа", [("80.00", 3, 6)])], text


def test_slash_forms_and_slash_as_block_separator() -> None:
    assert groups(parse_workout("Жим лёжа 80/6/3")) == [("Жим лёжа", [("80.00", 3, 6)])]
    assert groups(parse_workout("Жим лёжа 80 / 6 / 3")) == [("Жим лёжа", [("80.00", 3, 6)])]
    assert groups(parse_workout("Жим лёжа 80x6x3 / 90x4x3")) == [
        ("Жим лёжа", [("80.00", 3, 6), ("90.00", 3, 4)])
    ]
    assert groups(parse_workout("Жим лёжа 80 / 6 / 3 / 90 / 5 / 2")) == [
        ("Жим лёжа", [("80.00", 3, 6), ("90.00", 2, 5)])
    ]
    assert groups(parse_workout("Жим лёжа 80x6x3 / приседания 100x5x5")) == [
        ("Жим лёжа", [("80.00", 3, 6)]),
        ("Приседания", [("100.00", 5, 5)]),
    ]


def test_multiline_without_colon_and_numbered_exercises() -> None:
    text = """
    Жим лёжа
    80 на 1 на 6
    90 на 2 по 3
    Приседания
    100 на 5 по 5
    """
    assert groups(parse_workout(text)) == [
        ("Жим лёжа", [("80.00", 1, 6), ("90.00", 2, 3)]),
        ("Приседания", [("100.00", 5, 5)]),
    ]


def test_exercise_volume_helpers() -> None:
    result = parse_workout("Жим лёжа 80 на 1 на 6 и 90 на 2 по 3")
    exercise = result.exercises[0]
    assert exercise.total_sets == 3
    assert exercise.total_reps == 12
    assert exercise.volume_kg == Decimal("80.00") * 1 * 6 + Decimal("90.00") * 2 * 3
    assert exercise.max_weight_kg == Decimal("90.00")
    assert result.total_sets == 3
    assert result.total_volume_kg == Decimal("1020.00")


def test_trailing_note_warns_but_does_not_break_parsing() -> None:
    result = parse_workout("Жим лёжа 80x6, устал")
    assert groups(result) == [("Жим лёжа", [("80.00", 1, 6)])]
    assert result.warnings and "Устал" in result.warnings[0]


def test_errors() -> None:
    with pytest.raises(WorkoutParseError):
        parse_workout("")
    with pytest.raises(WorkoutParseError):
        parse_workout("   \n\t ")
    with pytest.raises(WorkoutParseError):
        parse_workout("Жим лёжа")
    with pytest.raises(WorkoutParseError):
        parse_workout("80x6x3")
    with pytest.raises(WorkoutParseError):
        parse_workout("Жим лёжа 0x6")
    with pytest.raises(WorkoutParseError):
        parse_workout("Жим лёжа 80x0")
    with pytest.raises(WorkoutParseError):
        parse_workout("Жим лёжа 80x6x101")
    with pytest.raises(WorkoutParseError):
        parse_workout("Жим лёжа 80x6x3x2")


def test_invalid_top_level_block_does_not_leave_garbage_pieces() -> None:
    with pytest.raises(WorkoutParseError):
        parse_workout("Жим лёжа 80x6x101")


def test_normalize_text() -> None:
    assert normalize_text("  Жим\t лёжа\u00a080x6  \r\n\r\n") == "Жим лёжа 80x6"
    assert normalize_text("восемьдесят на один на шесть") == "80 на 1 на 6"
    assert normalize_text("Жим одной рукой 20x10") == "Жим одной рукой 20x10"
