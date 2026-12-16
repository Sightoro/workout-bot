from app.exercise_resolver import (
    AUTO_MATCH_THRESHOLD,
    ExerciseNameResolver,
    ExistingExercise,
    clean_display_name,
    normalize_exercise_key,
    resolve_exercise_name,
)


def test_normalization_and_clean_display_name() -> None:
    assert normalize_exercise_key("  Жим   ЛЁЖА! ") == "жим лежа"
    # Латинская e внутри русского слова — типичная ошибка распознавания/ввода.
    assert normalize_exercise_key("жим лeжа") == "жим лежа"
    assert normalize_exercise_key("Жим лёжа (тяжёлый)") == "жим лежа тяжелый"
    assert clean_display_name("  жим   лёжа  ") == "Жим лёжа"
    assert clean_display_name("«приседания»") == "Приседания"


def test_catalog_exact_synonyms() -> None:
    cases = {
        "жим лежа": "Жим лёжа",
        "Жим штанги лёжа": "Жим лёжа",
        "жим штанги от груди": "Жим лёжа",
        "присед": "Приседания",
        "приседания со штангой на плечах": "Приседания",
        "становой тяги": "Становая тяга",  # слой морфологии
        "румынка": "Румынская тяга",
        "становая тяга на прямых ногах": "Румынская тяга",
        "тяга в наклоне": "Тяга штанги в наклоне",
        "тяга верхнего блока": "Тяга верхнего блока",
        "верхний блок": "Тяга верхнего блока",
        "нижний блок": "Тяга нижнего блока",
        "трицепс на блоке": "Разгибания на трицепс на блоке",
        "подъем на бицепс": "Подъём на бицепс",
        "бицепс": "Подъём на бицепс",
        "подъем гантелей на бицепс": "Подъём гантелей на бицепс",
        "молотки": "Подъём гантелей молотковым хватом",
        "французский жим лежа": "Французский жим",
        "разводка": "Разводка гантелей лёжа",
        "разводка гантелей лежа": "Разводка гантелей лёжа",
        "кроссовер": "Сведение рук в кроссовере",
        "жим ногами в тренажере": "Жим ногами",
        "жим стоя": "Жим штанги стоя",
        "жим сидя": "Жим штанги сидя",
        "жим гантелей": "Жим гантелей лёжа",
        "жим лежа с гантелями": "Жим гантелей лёжа",
        "сгибания ног": "Сгибания ног лёжа",
        "разгибания ног": "Разгибания ног сидя",
        "икры": "Подъёмы на носки стоя",
        "пресс": "Пресс: скручивания",
        "подъем ног на пресс": "Подъём ног на пресс",
        "отжимания от пола": "Отжимания",
        "отжимания на брусьях": "Отжимания на брусьях",
        "подтягивания на перекладине": "Подтягивания",
    }
    for raw, expected in cases.items():
        resolution = resolve_exercise_name(raw)
        assert resolution.canonical_name == expected, raw
        assert not resolution.is_new, raw
        assert not resolution.ambiguous, raw


def test_typos_and_asr_errors_are_resolved() -> None:
    cases = {
        "жым лежа": "Жим лёжа",
        "лежа жым": "Жим лёжа",
        "жым лёжа": "Жим лёжа",
        "стонавая тяга": "Становая тяга",
        "подъем на биципс": "Подъём на бицепс",
        "подъем на бицепса": "Подъём на бицепс",
        "триципс на блоке": "Разгибания на трицепс на блоке",
        "присидание": "Приседания",
        "приседаниа": "Приседания",
        "жим леха": "Жим лёжа",
        "тяга верхниго блока": "Тяга верхнего блока",
        "разводка гантелий лежа": "Разводка гантелей лёжа",
        "разгибания на триципс": "Разгибания на трицепс на блоке",
    }
    for raw, expected in cases.items():
        resolution = resolve_exercise_name(raw)
        assert resolution.canonical_name == expected, raw
        assert resolution.confidence >= AUTO_MATCH_THRESHOLD, raw
        assert resolution.method.endswith(("_fuzzy", "_morphology")), (raw, resolution.method)
        assert resolution.matched_existing_id is None


def test_context_guardrails_do_not_merge_different_exercises() -> None:
    resolver = ExerciseNameResolver(
        [
            ExistingExercise(1, "Сгибания ног с паузой"),
            ExistingExercise(2, "Тяга верхнего блока с паузой"),
            ExistingExercise(3, "Подъём на бицепс с паузой"),
            ExistingExercise(4, "Разводка гантелей лёжа с паузой"),
            ExistingExercise(5, "Тяга штанги в наклоне с паузой"),
        ]
    )
    conflicting = {
        "разгибания ног с паузой": "Сгибания ног с паузой",
        "тяга нижнего блока с паузой": "Тяга верхнего блока с паузой",
        "подъем на трицепс с паузой": "Подъём на бицепс с паузой",
        "разводка гантелей сидя с паузой": "Разводка гантелей лёжа с паузой",
        "тяга гантели в наклоне с паузой": "Тяга штанги в наклоне с паузой",
    }
    for raw, forbidden in conflicting.items():
        resolution = resolver.resolve(raw)
        assert resolution.canonical_name != forbidden, raw
        if resolution.matched_existing_id is not None:
            assert resolution.matched_existing_id not in {1, 2, 3, 4, 5}, (raw, resolution)


def test_alias_without_modifier_does_not_pull_in_other_variant() -> None:
    # В справочнике у «Разводка гантелей лёжа» есть короткий алиас «разводка
    # гантелей», но запрос «разводка гантелей сидя» не должен к нему прилипать.
    resolution = resolve_exercise_name("разводка гантелей сидя")
    assert resolution.canonical_name == "Разводка гантелей сидя"
    assert resolution.is_new
    assert resolution.canonical_name != "Разводка гантелей лёжа"

    resolution = resolve_exercise_name("разгибания ног лежа")
    assert resolution.canonical_name == "Разгибания ног лежа"
    assert resolution.is_new


def test_similar_but_different_exercises_resolve_separately() -> None:
    pairs = [
        ("жим лёжа", "жим лёжа узким хватом"),
        ("жим лёжа", "жим лёжа на наклонной скамье"),
        ("жим стоя", "жим сидя"),
        ("тяга верхнего блока", "тяга нижнего блока"),
        ("становая тяга", "румынская тяга"),
        ("становая тяга", "становая тяга сумо"),
        ("сгибания ног", "разгибания ног"),
        ("подъем на бицепс", "подъем гантелей на бицепс"),
        ("тяга штанги в наклоне", "тяга гантели в наклоне"),
        ("разводка гантелей лежа", "сведение рук в кроссовере"),
        ("жим ногами", "жим лёжа"),
        ("отжимания", "отжимания на брусьях"),
        ("махи гантелями в стороны", "махи гантелями перед собой"),
        ("французский жим", "жим лёжа"),
    ]
    for first, second in pairs:
        left = resolve_exercise_name(first)
        right = resolve_exercise_name(second)
        assert left.canonical_name != right.canonical_name, (first, second, left, right)


def test_user_library_aliases_and_fuzzy_memory() -> None:
    resolver = ExerciseNameResolver(
        [ExistingExercise(id=1, name="Тяга Смита", aliases=("тяга смитта",))]
    )

    exact = resolver.resolve("Тяга Смита")
    assert exact.canonical_name == "Тяга Смита"
    assert exact.matched_existing_id == 1
    assert exact.method == "existing_exact"

    saved_typo = resolver.resolve("тяга смитта")
    assert saved_typo.canonical_name == "Тяга Смита"
    assert saved_typo.matched_existing_id == 1
    assert saved_typo.method == "existing_exact"

    morphology = resolver.resolve("тяга смит")
    assert morphology.canonical_name == "Тяга Смита"
    assert morphology.matched_existing_id == 1
    assert morphology.method == "existing_morphology"

    fuzzy = resolver.resolve("тяга смитаа")
    assert fuzzy.canonical_name == "Тяга Смита"
    assert fuzzy.matched_existing_id == 1
    assert fuzzy.method == "existing_fuzzy"
    assert fuzzy.confidence >= AUTO_MATCH_THRESHOLD

    # Резолвер обучается в рамках сессии: новый алиас сразу доступен точно.
    resolver.register_alias(1, "Тяга Смита", "тяга в смите")
    learned = resolver.resolve("тяга в смите")
    assert learned.canonical_name == "Тяга Смита"
    assert learned.matched_existing_id == 1
    assert learned.method == "existing_exact"

    # А неизвестное упражнение не приклеивается к существующему.
    new = resolver.resolve("Тяга Смита в наклоне")
    assert new.is_new
    assert new.canonical_name == "Тяга Смита в наклоне"


def test_catalog_match_links_to_existing_user_canonical() -> None:
    resolver = ExerciseNameResolver([ExistingExercise(id=42, name="Жим лёжа")])

    synonym = resolver.resolve("жим штанги лёжа")
    assert synonym.canonical_name == "Жим лёжа"
    assert synonym.matched_existing_id == 42
    assert synonym.method == "catalog_exact"

    typo = resolver.resolve("жым лежа")
    assert typo.canonical_name == "Жим лёжа"
    assert typo.matched_existing_id == 42
    assert typo.method == "existing_fuzzy"


def test_unknown_exercise_stays_new() -> None:
    for raw in ("Тяга Смита", "Какое-то новое упражнение", "жим", "тяга", "приседания с гантелями"):
        resolution = resolve_exercise_name(raw)
        assert resolution.is_new, raw
        assert resolution.canonical_name == clean_display_name(raw)
        assert resolution.confidence < AUTO_MATCH_THRESHOLD, raw
        assert resolution.matched_existing_id is None


def test_new_exercise_display_name_is_cleaned() -> None:
    resolution = resolve_exercise_name("  какое-то   новое упражнение  ")
    assert resolution.is_new
    assert resolution.canonical_name == "Какое-то новое упражнение"
