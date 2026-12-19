from decimal import Decimal

import pytest

from app.parser import WorkoutParseError, parse_bodyweight_workout, parse_workout


def groups(result):
    return [
        (
            exercise.name,
            [(str(group.weight_kg), group.sets, group.reps) for group in exercise.groups],
        )
        for exercise in result.exercises
    ]


def test_bodyweight_sets_and_reps_formats() -> None:
    cases = [
        "Отжимания 3x15",
        "Отжимания 3х15",
        "Отжимания 3*15",
        "Отжимания 3×15",
        "Отжимания 3/15",
        "Отжимания 3 x 15",
        "Отжимания 3x15 повторений",
        "Отжимания 3x15 раз",
        "Отжимания 3 подхода по 15",
        "Отжимания 3 подхода по 15 повторений",
        "Отжимания 3 подхода × 15",
        "Отжимания 3 по 15",
        "Отжимания 3 на 15",
        "Отжимания 15 повторений 3 подхода",
        "Отжимания 15 раз 3 подхода",
        "Отжимания 15 повторений 3 подхода",
    ]
    for text in cases:
        result = parse_bodyweight_workout(text)
        assert result.kind == "bodyweight", text
        assert groups(result) == [("Отжимания", [("0.00", 3, 15)])], text
        assert result.exercises[0].volume_kg == Decimal("0")


def test_bodyweight_single_set_formats() -> None:
    for text in ("Отжимания 15 повторений", "Отжимания 15 раз"):
        result = parse_bodyweight_workout(text)
        assert groups(result) == [("Отжимания", [("0.00", 1, 15)])], text


def test_bodyweight_multiple_exercises_and_groups() -> None:
    result = parse_bodyweight_workout(
        "Подтягивания 3x10, отжимания 3 подхода по 15\n"
        "Планка 3x60, потом 4x45\n"
        "Приседания 3x20, выпады 3x12"
    )
    assert groups(result) == [
        ("Подтягивания", [("0.00", 3, 10)]),
        ("Отжимания", [("0.00", 3, 15)]),
        ("Планка", [("0.00", 3, 60), ("0.00", 4, 45)]),
        ("Приседания", [("0.00", 3, 20)]),
        ("Выпады", [("0.00", 3, 12)]),
    ]


def test_bodyweight_mode_accepts_explicit_weight_in_kg() -> None:
    # Если вес всё же указан явно (подтягивания с отягощением) — он сохраняется.
    result = parse_bodyweight_workout("Подтягивания 10 кг 3x8")
    assert groups(result) == [("Подтягивания", [("10.00", 3, 8)])]
    assert result.kind == "bodyweight"

    result = parse_bodyweight_workout("Подтягивания 3x8 с весом 10 кг")
    assert groups(result) == [("Подтягивания", [("10.00", 3, 8)])]


def test_bodyweight_mode_decimal_is_explicit_weight() -> None:
    # Дробное число не может быть числом подходов — это явный вес 2,5 кг.
    result = parse_bodyweight_workout("Отжимания 2,5x10")
    assert groups(result) == [("Отжимания", [("2.50", 1, 10)])]


def test_bodyweight_errors() -> None:
    with pytest.raises(WorkoutParseError):
        parse_bodyweight_workout("")
    with pytest.raises(WorkoutParseError):
        parse_bodyweight_workout("3x10")
    with pytest.raises(WorkoutParseError):
        parse_bodyweight_workout("Отжимания 0x10")
    with pytest.raises(WorkoutParseError):
        parse_bodyweight_workout("Отжимания 3x1001")
    with pytest.raises(WorkoutParseError):
        parse_bodyweight_workout("Отжимания 101x10")


def test_gym_mode_understands_bodyweight_exercises_without_kg() -> None:
    result = parse_workout("Отжимания 3x15, подтягивания 4x8, планка 3x60")
    assert result.kind == "gym"
    assert groups(result) == [
        ("Отжимания", [("0.00", 3, 15)]),
        ("Подтягивания", [("0.00", 4, 8)]),
        ("Планка", [("0.00", 3, 60)]),
    ]


def test_mixed_weighted_and_bodyweight_exercises_in_one_workout() -> None:
    result = parse_workout(
        "жим лёжа 80x6x3, подтягивания 3x10, отжимания 3 подхода по 15, "
        "планка 3x60, приседания 100x5x5"
    )
    assert groups(result) == [
        ("Жим лёжа", [("80.00", 3, 6)]),
        ("Подтягивания", [("0.00", 3, 10)]),
        ("Отжимания", [("0.00", 3, 15)]),
        ("Планка", [("0.00", 3, 60)]),
        ("Приседания", [("100.00", 5, 5)]),
    ]


def test_ambiguous_two_number_blocks_keep_weight_for_gym_exercises() -> None:
    # «Жим лёжа 3x10» без «кг» — это по-прежнему 3 кг × 10 повторений (как раньше).
    assert groups(parse_workout("Жим лёжа 3x10")) == [("Жим лёжа", [("3.00", 1, 10)])]
    assert groups(parse_workout("Жим гантелей сидя 12x15")) == [
        ("Жим гантелей сидя", [("12.00", 1, 15)])
    ]
    # Подтягивания с весом в формате 3 чисел остаются силовыми.
    assert groups(parse_workout("Подтягивания 10x5x3")) == [
        ("Подтягивания", [("10.00", 3, 5)])
    ]
    assert groups(parse_workout("Подтягивания 3x10 с весом 10 кг")) == [
        ("Подтягивания", [("10.00", 3, 10)])
    ]


def test_auto_mode_detects_kind_by_weight() -> None:
    bodyweight = parse_workout("Отжимания 3x15, подтягивания 3x10", mode="auto")
    assert bodyweight.kind == "bodyweight"
    assert bodyweight.total_volume_kg == Decimal("0")

    gym = parse_workout("Жим лёжа 80x6x3", mode="auto")
    assert gym.kind == "gym"

    mixed = parse_workout("Жим лёжа 80x6x3, подтягивания 3x10", mode="auto")
    assert mixed.kind == "gym"

    weightless_only_form = parse_workout("Приседания 3 подхода по 20", mode="auto")
    assert weightless_only_form.kind == "bodyweight"
    assert groups(weightless_only_form) == [("Приседания", [("0.00", 3, 20)])]


def test_soft_bodyweight_squats_heuristic() -> None:
    # «Приседания 3x20» без «кг» — 3 подхода по 20 (свой вес), а не 3 кг.
    auto = parse_workout("Приседания 3x20", mode="auto")
    assert auto.kind == "bodyweight"
    assert groups(auto) == [("Приседания", [("0.00", 3, 20)])]

    # Большой вес или третье число — это штанга.
    heavy = parse_workout("Приседания 80x6", mode="auto")
    assert heavy.kind == "gym"
    assert groups(heavy) == [("Приседания", [("80.00", 1, 6)])]

    barbell = parse_workout("Приседания со штангой 3x20", mode="auto")
    assert barbell.kind == "gym"
    assert groups(barbell) == [("Приседания со штангой", [("3.00", 1, 20)])]

    explicit_kg = parse_workout("Приседания 10 кг 3x20", mode="auto")
    assert explicit_kg.kind == "gym"
    assert groups(explicit_kg) == [("Приседания", [("10.00", 3, 20)])]


def test_unknown_mode_rejected() -> None:
    with pytest.raises(ValueError):
        parse_workout("Жим лёжа 80x6", mode="cardio")
