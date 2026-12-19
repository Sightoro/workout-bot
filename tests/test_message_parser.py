from datetime import date

from app.message_parser import find_date_mentions, parse_message

TODAY = date(2026, 12, 19)


def summarize(text: str, today: date = TODAY):
    result = parse_message(text, today=today)
    return [
        {
            "date": item.performed_on.isoformat(),
            "kind": item.parsed.kind,
            "note": item.parsed.note,
            "exercises": [
                (
                    exercise.name,
                    [(str(group.weight_kg), group.sets, group.reps) for group in exercise.groups],
                )
                for exercise in item.parsed.exercises
            ],
        }
        for item in result.workouts
    ]


# ---------------------------------------------------------------------------
# Простые отметки тренировок
# ---------------------------------------------------------------------------


def test_simple_markers() -> None:
    assert summarize("Волейбол") == [
        {"date": "2026-12-19", "kind": "volleyball", "note": None, "exercises": []}
    ]
    assert summarize("волейбол!") == [
        {"date": "2026-12-19", "kind": "volleyball", "note": None, "exercises": []}
    ]
    assert summarize("Зал") == [
        {"date": "2026-12-19", "kind": "gym", "note": None, "exercises": []}
    ]
    assert summarize("С собственным весом") == [
        {"date": "2026-12-19", "kind": "bodyweight", "note": None, "exercises": []}
    ]
    assert summarize("Свой вес") == [
        {"date": "2026-12-19", "kind": "bodyweight", "note": None, "exercises": []}
    ]


def test_marker_notes() -> None:
    assert summarize("Волейбол 2 часа")[0]["note"] == "2 часа"
    assert summarize("Играл в волейбол 2 часа")[0]["note"] == "2 часа"
    assert summarize("Играли в волейбол, 3 партии")[0]["note"] == "3 партии"
    assert summarize("Волейбол 1.5 часа")[0]["note"] == "1.5 часа"
    assert summarize("Зал, спина")[0]["note"] == "спина"
    assert summarize("Зал: спина и руки")[0]["note"] == "спина и руки"
    assert summarize("Был в зале")[0]["note"] is None
    assert summarize("Сходил в зал")[0]["note"] is None
    assert summarize("Тренировка в зале")[0]["note"] is None
    assert summarize("С собственным весом: турник во дворе")[0]["note"] == "турник во дворе"
    # Повтор того же вида — всё ещё одна тренировка.
    merged = summarize("С собственным весом: без инвентаря")
    assert len(merged) == 1 and merged[0]["kind"] == "bodyweight"
    merged_gym = summarize("Зал: жим лёжа 80x6x3 и зал: приседания 100x5x5")
    assert len(merged_gym) == 1
    assert merged_gym[0]["exercises"] == [
        ("Жим лёжа", [("80.00", 3, 6)]),
        ("Приседания", [("100.00", 5, 5)]),
    ]


def test_marker_typos_and_slang() -> None:
    assert summarize("Валейбол 2 часа")[0]["kind"] == "volleyball"
    assert summarize("Валейбол 2 часа")[0]["note"] == "2 часа"
    assert summarize("Залл")[0]["kind"] == "gym"
    assert summarize("Тренажорка")[0]["kind"] == "gym"
    assert summarize("Собствинным весом")[0]["kind"] == "bodyweight"
    assert summarize("Воркаут")[0]["kind"] == "bodyweight"
    assert summarize("Без веса")[0]["kind"] == "bodyweight"
    assert summarize("Офп")[0]["kind"] == "bodyweight"


def test_emoji_button_texts() -> None:
    assert summarize("🏐 Волейбол")[0]["kind"] == "volleyball"
    assert summarize("🏋️ Зал")[0]["kind"] == "gym"
    assert summarize("🤸 Свой вес")[0]["kind"] == "bodyweight"


# ---------------------------------------------------------------------------
# Упражнения: зал, свой вес, смешанные тренировки
# ---------------------------------------------------------------------------


def test_gym_exercises_with_and_without_kind_header() -> None:
    assert summarize("Жим лёжа 80 на 1 на 6, затем 90 на 2 по 3") == [
        {
            "date": "2026-12-19",
            "kind": "gym",
            "note": None,
            "exercises": [("Жим лёжа", [("80.00", 1, 6), ("90.00", 2, 3)])],
        }
    ]
    assert summarize("Зал: жим лёжа 80x6x3, приседания 100x5x5") == [
        {
            "date": "2026-12-19",
            "kind": "gym",
            "note": None,
            "exercises": [
                ("Жим лёжа", [("80.00", 3, 6)]),
                ("Приседания", [("100.00", 5, 5)]),
            ],
        }
    ]
    assert summarize("Тренировка в зале: жим лёжа 80x6x3")[0]["exercises"] == [
        ("Жим лёжа", [("80.00", 3, 6)])
    ]
    assert summarize("Вчера в зале жим лёжа 80x6") == [
        {
            "date": "2026-12-18",
            "kind": "gym",
            "note": None,
            "exercises": [("Жим лёжа", [("80.00", 1, 6)])],
        }
    ]


def test_bodyweight_exercises() -> None:
    assert summarize("С собственным весом: подтягивания 3x10, отжимания 3x15, планка 3x60") == [
        {
            "date": "2026-12-19",
            "kind": "bodyweight",
            "note": None,
            "exercises": [
                ("Подтягивания", [("0.00", 3, 10)]),
                ("Отжимания", [("0.00", 3, 15)]),
                ("Планка", [("0.00", 3, 60)]),
            ],
        }
    ]
    assert summarize("Отжимания 3x15")[0]["kind"] == "bodyweight"
    assert summarize("Подтягивания 3 подхода по 10")[0]["kind"] == "bodyweight"
    assert summarize("Приседания 3x20") == [
        {
            "date": "2026-12-19",
            "kind": "bodyweight",
            "note": None,
            "exercises": [("Приседания", [("0.00", 3, 20)])],
        }
    ]
    assert summarize("Без веса: приседания 3x20, выпады 3x12")[0]["exercises"] == [
        ("Приседания", [("0.00", 3, 20)]),
        ("Выпады", [("0.00", 3, 12)]),
    ]


def test_mixed_gym_and_bodyweight_exercises() -> None:
    result = summarize("Зал: жим лёжа 80x6x3, подтягивания 3x10, отжимания 3x15")
    assert len(result) == 1
    assert result[0]["kind"] == "gym"
    assert result[0]["exercises"] == [
        ("Жим лёжа", [("80.00", 3, 6)]),
        ("Подтягивания", [("0.00", 3, 10)]),
        ("Отжимания", [("0.00", 3, 15)]),
    ]


def test_explicit_kind_without_exercises_keeps_note() -> None:
    assert summarize("Зал: работал над техникой") == [
        {
            "date": "2026-12-19",
            "kind": "gym",
            "note": "работал над техникой",
            "exercises": [],
        }
    ]


# ---------------------------------------------------------------------------
# Несколько тренировок в одном сообщении
# ---------------------------------------------------------------------------


def test_multiple_kinds_in_one_message() -> None:
    assert [item["kind"] for item in summarize("Волейбол и зал")] == [
        "volleyball",
        "gym",
    ]
    assert [item["kind"] for item in summarize("Волейбол, зал, свой вес")] == [
        "volleyball",
        "gym",
        "bodyweight",
    ]
    both = summarize("Волейбол и зал: жим лёжа 80x6x3")
    assert [item["kind"] for item in both] == ["volleyball", "gym"]
    assert both[1]["exercises"] == [("Жим лёжа", [("80.00", 3, 6)])]

    gym_then_volley = summarize("Зал: жим лёжа 80x6x3, волейбол")
    assert [item["kind"] for item in gym_then_volley] == ["gym", "volleyball"]
    assert gym_then_volley[0]["exercises"] == [("Жим лёжа", [("80.00", 3, 6)])]
    assert gym_then_volley[1]["exercises"] == []

    multiline = summarize("Волейбол\nЗал: жим лёжа 80x6x3")
    assert [item["kind"] for item in multiline] == ["volleyball", "gym"]

    # Упражнения перед отметкой другого вида не теряются.
    bench_then_volley = summarize("Жим лёжа 80x6, волейбол")
    assert [item["kind"] for item in bench_then_volley] == ["gym", "volleyball"]
    assert bench_then_volley[0]["exercises"] == [("Жим лёжа", [("80.00", 1, 6)])]


def test_kind_header_after_exercises() -> None:
    # «Жим 80x6, зал» — это одна тренировка в зале.
    result = summarize("Жим лёжа 80x6, зал")
    assert len(result) == 1
    assert result[0]["kind"] == "gym"
    assert result[0]["exercises"] == [("Жим лёжа", [("80.00", 1, 6)])]


# ---------------------------------------------------------------------------
# Даты
# ---------------------------------------------------------------------------


def test_find_date_mentions() -> None:
    def dates(text: str, today: date = TODAY):
        return [(m.start, m.end, m.value.isoformat()) for m in find_date_mentions(text, today=today)]

    assert dates("Вчера волейбол") == [(0, 5, "2026-12-18")]
    assert dates("Позавчера волейбол") == [(0, 9, "2026-12-17")]
    assert dates("Зал сегодня") == [(4, 11, "2026-12-19")]
    assert [d[2] for d in dates("15.12 зал")] == ["2026-12-15"]
    assert [d[2] for d in dates("15/12/2026 зал")] == ["2026-12-15"]
    assert [d[2] for d in dates("зал 15 декабря")] == ["2026-12-15"]
    assert [d[2] for d in dates("15 декабря 2025 волейбол")] == ["2025-12-15"]
    assert [d[2] for d in dates("зал 5 янв")] == ["2026-01-05"]
    # «15 декабря» в январе — это прошлый год.
    assert [d[2] for d in dates("15 декабря волейбол", today=date(2026, 1, 10))] == [
        "2025-12-15"
    ]
    # Будущая дата без года трактуется как прошлый год, с годом — игнорируется.
    january = date(2026, 1, 10)
    assert [d[2] for d in dates("20 декабря волейбол", today=january)] == ["2025-12-20"]
    assert dates("20 декабря 2026 волейбол", today=january) == []
    # Длительности, десятичные числа и несуществующие даты — не даты.
    assert dates("Волейбол 1.5 часа") == []
    assert dates("Жим лёжа 82.5x5x3") == []
    assert dates("Жим лёжа 82,5x5") == []
    assert dates("32.13 зал") == []
    assert dates("30.02 зал") == []


def test_relative_dates_in_messages() -> None:
    assert summarize("Вчера волейбол") == [
        {"date": "2026-12-18", "kind": "volleyball", "note": None, "exercises": []}
    ]
    assert summarize("Позавчера волейбол 1.5 часа") == [
        {"date": "2026-12-17", "kind": "volleyball", "note": "1.5 часа", "exercises": []}
    ]
    assert summarize("Вчера жим 80x6") == [
        {
            "date": "2026-12-18",
            "kind": "gym",
            "note": None,
            "exercises": [("Жим", [("80.00", 1, 6)])],
        }
    ]
    assert summarize("Жим 80x6 вчера")[0]["date"] == "2026-12-18"


def test_multiple_dates_in_one_message() -> None:
    assert summarize("Вчера волейбол, сегодня зал") == [
        {"date": "2026-12-18", "kind": "volleyball", "note": None, "exercises": []},
        {"date": "2026-12-19", "kind": "gym", "note": None, "exercises": []},
    ]
    assert [item["date"] for item in summarize("Вчера волейбол, зал")] == [
        "2026-12-18",
        "2026-12-18",
    ]
    assert [item["date"] for item in summarize("Волейбол вчера, зал")] == [
        "2026-12-18",
        "2026-12-18",
    ]
    assert [item["date"] for item in summarize("Волейбол вчера, зал сегодня")] == [
        "2026-12-18",
        "2026-12-19",
    ]
    mixed = summarize("Вчера жим 80x6, сегодня приседания 100x5x5")
    assert [(item["date"], item["exercises"][0][0]) for item in mixed] == [
        ("2026-12-18", "Жим"),
        ("2026-12-19", "Приседания"),
    ]
    assert summarize("Вчера жим 80x6 и приседания 100x5x5") == [
        {
            "date": "2026-12-18",
            "kind": "gym",
            "note": None,
            "exercises": [
                ("Жим", [("80.00", 1, 6)]),
                ("Приседания", [("100.00", 5, 5)]),
            ],
        }
    ]
    assert [item["date"] for item in summarize("Вчера, сегодня волейбол")] == ["2026-12-19"]


def test_explicit_dates_in_messages() -> None:
    assert summarize("15.12 зал: жим 80x6x3")[0]["date"] == "2026-12-15"
    assert summarize("Зал 15 декабря: жим 80x6x3")[0]["date"] == "2026-12-15"
    assert summarize("15 декабря 2026 волейбол")[0]["date"] == "2026-12-15"
    assert summarize("Волейбол 15.12")[0]["date"] == "2026-12-15"


# ---------------------------------------------------------------------------
# Ошибки и частичный разбор
# ---------------------------------------------------------------------------


def test_unknown_and_empty_messages() -> None:
    assert parse_message("", today=TODAY).is_empty
    assert parse_message("   ", today=TODAY).is_empty
    only_date = parse_message("вчера", today=TODAY)
    assert only_date.is_empty
    unknown = parse_message("абракадабра", today=TODAY)
    assert unknown.is_empty
    assert unknown.errors and "абракадабра" in unknown.errors[0]
    garbage_blocks = parse_message("82.5x5x3", today=TODAY)
    assert garbage_blocks.is_empty
    assert garbage_blocks.errors


def test_invalid_block_is_reported_and_not_saved_as_marker() -> None:
    result = parse_message("Зал: жим лёжа 80x6x101", today=TODAY)
    assert result.is_empty
    assert result.errors and "80x6x101" in result.errors[0]

    bodyweight = parse_message("С собственным весом: отжимания 101x10", today=TODAY)
    assert bodyweight.is_empty
    assert bodyweight.errors and "101x10" in bodyweight.errors[0]


def test_partial_parse_keeps_valid_workouts_and_reports_errors() -> None:
    result = parse_message("Волейбол и зал: жим лёжа 80x6x101", today=TODAY)
    assert [item.parsed.kind for item in result.workouts] == ["volleyball"]
    assert result.errors and "80x6x101" in result.errors[0]


def test_trailing_note_warning_is_propagated() -> None:
    result = parse_message("Жим лёжа 80x6, устал", today=TODAY)
    assert len(result.workouts) == 1
    assert result.warnings and "Устал" in result.warnings[0]


def test_greetings_thanks_and_duration_units_are_cleaned() -> None:
    assert summarize("Доброе утро, волейбол 2 часа") == [
        {"date": "2026-12-19", "kind": "volleyball", "note": "2 часа", "exercises": []}
    ]
    assert summarize("Волейбол, спасибо")[0]["note"] is None
    assert summarize("Волейбол 1.5 ч")[0]["note"] == "1.5 ч"
    assert summarize("Волейбол 1.5 ч")[0]["date"] == "2026-12-19"


def test_trailing_dates_with_punctuation_apply_to_current_workout() -> None:
    for text in ("Волейбол, вчера", "Волейбол — вчера"):
        result = summarize(text)
        assert len(result) == 1, text
        assert result[0]["date"] == "2026-12-18", text
        assert result[0]["kind"] == "volleyball", text
    note_case = summarize("Волейбол, вчера, 2 часа")
    assert len(note_case) == 1
    assert note_case[0]["date"] == "2026-12-18"
    assert note_case[0]["note"] == "2 часа"
    gym = summarize("Зал, вчера жим 80x6x3")
    assert len(gym) == 1
    assert gym[0]["date"] == "2026-12-18"
    assert gym[0]["kind"] == "gym"
    assert gym[0]["exercises"] == [("Жим", [("80.00", 3, 6)])]


def test_plank_time_units_are_understood() -> None:
    assert summarize("Планка 3x60 сек")[0]["exercises"] == [("Планка", [("0.00", 3, 60)])]
    assert summarize("Планка 3x60 сек")[0]["kind"] == "bodyweight"
    assert summarize("Планка 3x60 сек")[1:] == []  # без предупреждений о хвосте
    result = parse_message("Планка 3x60 сек, потом 2x45 сек", today=TODAY)
    assert result.errors == [] and result.warnings == []
    assert result.workouts[0].parsed.exercises[0].groups[1].reps == 45
    assert summarize("Планка 3 подхода по 60 секунд")[0]["exercises"] == [
        ("Планка", [("0.00", 3, 60)])
    ]


# ---------------------------------------------------------------------------
# Заполнение задним числом
# ---------------------------------------------------------------------------


def test_backdated_explicit_date_formats() -> None:
    assert summarize("12.03.2025 зал: жим лёжа 80x6x3") == [
        {
            "date": "2025-03-12",
            "kind": "gym",
            "note": None,
            "exercises": [("Жим лёжа", [("80.00", 3, 6)])],
        }
    ]
    assert summarize("12.03.25 волейбол")[0]["date"] == "2025-03-12"
    assert summarize("12/03/2025 волейбол")[0]["date"] == "2025-03-12"
    assert summarize("12 марта 2025 волейбол")[0]["date"] == "2025-03-12"
    assert summarize("12 марта волейбол")[0]["date"] == "2026-03-12"
    assert summarize("1-го декабря зал")[0]["date"] == "2026-12-01"
    assert summarize("1-го декабря 2025 зал")[0]["date"] == "2025-12-01"
    assert summarize("1 декабря зал")[0]["date"] == "2026-12-01"
    assert summarize("2025-12-15 волейбол")[0]["date"] == "2025-12-15"
    assert summarize("1 августа 2025 зал")[0]["date"] == "2025-08-01"
    assert summarize("1 август 2025 зал")[0]["date"] == "2025-08-01"
    assert summarize("1 марта 2025 волейбол")[0]["date"] == "2025-03-01"
    assert summarize("12 дек 2025 волейбол")[0]["date"] == "2025-12-12"
    assert summarize("Зал за 13.12.2025") == [
        {"date": "2025-12-13", "kind": "gym", "note": None, "exercises": []}
    ]


def test_relative_days_ago_backdating() -> None:
    assert summarize("3 дня назад волейбол") == [
        {"date": "2026-12-16", "kind": "volleyball", "note": None, "exercises": []}
    ]
    assert summarize("3 дня тому назад волейбол 2 часа")[0]["date"] == "2026-12-16"
    assert summarize("3 дня тому назад волейбол 2 часа")[0]["note"] == "2 часа"
    assert summarize("неделю назад зал: приседания 100x5x5") == [
        {
            "date": "2026-12-12",
            "kind": "gym",
            "note": None,
            "exercises": [("Приседания", [("100.00", 5, 5)])],
        }
    ]
    assert summarize("2 недели назад отжимания 3x15") == [
        {
            "date": "2026-12-05",
            "kind": "bodyweight",
            "note": None,
            "exercises": [("Отжимания", [("0.00", 3, 15)])],
        }
    ]
    assert summarize("пару недель назад волейбол")[0]["date"] == "2026-12-05"
    assert summarize("месяц назад волейбол")[0]["date"] == "2026-11-19"
    assert summarize("два месяца назад зал")[0]["date"] == "2026-10-19"
    assert summarize("год назад волейбол")[0]["date"] == "2025-12-19"
    assert summarize("5 лет назад зал")[0]["date"] == "2021-12-19"
    assert summarize("день назад волейбол")[0]["date"] == "2026-12-18"
    # Некорректные/нулевые значения не превращаются в дату.
    odd = summarize("0 дней назад волейбол")
    assert odd[0]["date"] == "2026-12-19"
    assert odd[0]["note"] == "0 дней назад"


def test_months_and_years_ago_clamp_day() -> None:
    end_of_march = date(2026, 3, 31)
    assert summarize("месяц назад волейбол", today=end_of_march)[0]["date"] == "2026-02-28"
    leap_day = date(2024, 2, 29)
    assert summarize("год назад зал", today=leap_day)[0]["date"] == "2023-02-28"
    assert summarize("12 месяцев назад волейбол", today=leap_day)[0]["date"] == "2023-02-28"


def test_several_backdated_workouts_in_one_message() -> None:
    result = summarize("12.03.2025 волейбол, 3 дня назад зал, вчера отжимания 3x15")
    assert [(item["date"], item["kind"]) for item in result] == [
        ("2025-03-12", "volleyball"),
        ("2026-12-16", "gym"),
        ("2026-12-18", "bodyweight"),
    ]
    assert result[2]["exercises"] == [("Отжимания", [("0.00", 3, 15)])]


def test_future_dates_are_rejected_with_explanation() -> None:
    for text, label in (
        ("завтра волейбол", "завтра"),
        ("послезавтра зал", "послезавтра"),
        ("01.01.2027 волейбол", "01.01.2027"),
        ("Волейбол 01.01.2027", "01.01.2027"),
        ("1 января 2027 зал", "1 января 2027"),
        ("2027-01-01 волейбол", "2027-01-01"),
    ):
        result = parse_message(text, today=TODAY)
        assert result.is_empty, text
        assert len(result.errors) == 1, (text, result.errors)
        assert label in result.errors[0], (text, result.errors[0])
        assert "в будущем" in result.errors[0], (text, result.errors[0])

    # Корректные прошедшие тренировки из того же сообщения сохраняются.
    partial = parse_message("Вчера волейбол, 01.01.2027 зал", today=TODAY)
    assert [(item.performed_on.isoformat(), item.parsed.kind) for item in partial.workouts] == [
        ("2026-12-18", "volleyball")
    ]
    assert partial.errors and "01.01.2027" in partial.errors[0]

    two_backdated = parse_message("Вчера волейбол, 2025-12-15 зал: жим 80x6x3", today=TODAY)
    assert [(item.performed_on.isoformat(), item.parsed.kind) for item in two_backdated.workouts] == [
        ("2026-12-18", "volleyball"),
        ("2025-12-15", "gym"),
    ]
    assert two_backdated.errors == []


def test_find_date_mentions_backdated_formats() -> None:
    def values(text: str, today: date = TODAY):
        return [m.value.isoformat() for m in find_date_mentions(text, today=today)]

    assert values("3 дня назад волейбол") == ["2026-12-16"]
    assert values("неделю назад зал") == ["2026-12-12"]
    assert values("2025-12-15 волейбол") == ["2025-12-15"]
    assert values("1-го декабря зал") == ["2026-12-01"]
    assert values("завтра волейбол") == []
    assert values("01.01.2027 волейбол") == []
