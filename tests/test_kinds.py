from app.kinds import (
    BODYWEIGHT,
    GYM,
    VOLLEYBALL,
    WORKOUT_KINDS,
    find_kind_mentions,
    get_kind_info,
    is_bodyweight_exercise,
    is_soft_bodyweight_exercise,
    kind_label,
)


def kinds_of(text: str) -> list[tuple[str, str]]:
    return [(mention.kind, mention.text) for mention in find_kind_mentions(text)]


def test_metadata_for_all_kinds() -> None:
    assert set(WORKOUT_KINDS) == {GYM, VOLLEYBALL, BODYWEIGHT}
    assert get_kind_info(GYM).label == "Зал"
    assert get_kind_info(VOLLEYBALL).label == "Волейбол"
    assert get_kind_info(BODYWEIGHT).label == "Свой вес"
    assert get_kind_info(BODYWEIGHT).title == "С собственным весом"
    # Символы и цвета различаются, чтобы календарь был наглядным.
    symbols = {info.symbol for info in WORKOUT_KINDS.values()}
    colors = {info.color for info in WORKOUT_KINDS.values()}
    assert len(symbols) == 3
    assert len(colors) == 3
    # Неизвестный вид безопасно считается залом.
    assert kind_label("unknown").lower() == "зал"
    assert kind_label(None).lower() == "зал"


def test_simple_kind_words() -> None:
    assert kinds_of("Волейбол") == [(VOLLEYBALL, "Волейбол")]
    assert kinds_of("волейбол!") == [(VOLLEYBALL, "волейбол")]
    assert kinds_of("Зал") == [(GYM, "Зал")]
    assert kinds_of("С собственным весом") == [(BODYWEIGHT, "С собственным весом")]
    assert kinds_of("свой вес") == [(BODYWEIGHT, "свой вес")]
    assert kinds_of("без веса") == [(BODYWEIGHT, "без веса")]
    assert kinds_of("воркаут") == [(BODYWEIGHT, "воркаут")]


def test_kind_word_forms_and_phrases() -> None:
    assert kinds_of("Вчера в зале тяга 100x5") == [(GYM, "в зале")]
    assert kinds_of("Сходил в тренажерный зал") == [(GYM, "в тренажерный зал")]
    assert kinds_of("Был в качалке") == [(GYM, "в качалке")]
    assert kinds_of("Пляжный волейбол") == [(VOLLEYBALL, "Пляжный волейбол")]
    assert kinds_of("Играл в волейбол 2 часа") == [(VOLLEYBALL, "в волейбол")]
    assert kinds_of("Тренировка с собственным весом") == [
        (BODYWEIGHT, "с собственным весом")
    ]
    assert kinds_of("Занятие без железа") == [(BODYWEIGHT, "без железа")]
    assert kinds_of("Круговая тренировка") == [(BODYWEIGHT, "Круговая тренировка")]


def test_typos_are_recognized_by_fuzzy_layer() -> None:
    assert kinds_of("валейбол")[0][0] == VOLLEYBALL
    assert kinds_of("волейболл")[0][0] == VOLLEYBALL
    assert kinds_of("залл")[0][0] == GYM
    assert kinds_of("тренажорка")[0][0] == GYM
    assert kinds_of("собствинным весом")[0][0] == BODYWEIGHT
    assert kinds_of("собственым весом")[0][0] == BODYWEIGHT
    assert kinds_of("варкаут")[0][0] == BODYWEIGHT
    assert kinds_of("bodyveight")[0][0] == BODYWEIGHT


def test_multiple_mentions_without_overlaps() -> None:
    mentions = find_kind_mentions("Волейбол и зал, потом свой вес")
    assert [m.kind for m in mentions] == [VOLLEYBALL, GYM, BODYWEIGHT]
    # Позиции указывают на исходный текст (регистр сохранён).
    assert "Волейбол" == "Волейбол и зал, потом свой вес"[mentions[0].start:mentions[0].end]


def test_no_false_positives_inside_other_words_and_exercises() -> None:
    assert kinds_of("Жим лёжа 80x6x3") == []
    assert kinds_of("Приседания 100 на 5 по 5") == []
    # «зал» внутри других слов не считается упоминанием вида.
    assert kinds_of("Вокзальная тяга 100x5") == []
    assert kinds_of("Отжимания 3x15") == []
    assert kinds_of("Подтягивания 3x10") == []
    # Слово «вес» само по себе — не «свой вес».
    assert kinds_of("Жим лёжа вес 80x6") == []
    assert kinds_of("") == []


def test_bodyweight_exercise_detection() -> None:
    for name in (
        "Отжимания",
        "Отжимания от пола",
        "Отжимания на брусьях",
        "Подтягивания",
        "Подтягивания на перекладине",
        "Планка",
        "Пресс: скручивания",
        "Подъём ног на пресс",
        "Берпи",
        "Выпады",
        "Воздушные приседания",
        "Турник",
    ):
        assert is_bodyweight_exercise(name), name

    for name in (
        "Жим лёжа",
        "Приседания",
        "Становая тяга",
        "Жим на брусьях",
        "Подтягивания с весом",
        "Отжимания с весом",
        "Ягодичный мост со штангой",
        "Тяга верхнего блока",
        "Разводка гантелей лёжа",
    ):
        assert not is_bodyweight_exercise(name), name


def test_soft_bodyweight_exercise_detection() -> None:
    assert is_soft_bodyweight_exercise("Приседания")
    assert is_soft_bodyweight_exercise("Воздушные приседания")
    assert is_soft_bodyweight_exercise("Выпады")
    assert is_soft_bodyweight_exercise("Ягодичный мост")
    assert not is_soft_bodyweight_exercise("Приседания со штангой")
    assert not is_soft_bodyweight_exercise("Жим лёжа")
    assert not is_soft_bodyweight_exercise("Становая тяга")
