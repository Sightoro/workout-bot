from datetime import date, datetime, timezone

from aiogram.types import Chat, Message, Voice

from app.bot import (
    _extract_voice_transcript,
    _split_long_message,
    _workout_date,
)


def make_voice_message(**voice_extra) -> Message:
    voice = Voice(
        file_id="file-id",
        file_unique_id="unique-id",
        duration=4,
        **voice_extra,
    )
    return Message(
        message_id=1,
        date=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
        chat=Chat(id=555, type="private"),
        voice=voice,
    )


def test_extract_voice_transcript_from_voice_extra() -> None:
    message = make_voice_message(transcript="Жим лёжа 80 на 1 на 6")
    assert _extract_voice_transcript(message) == "Жим лёжа 80 на 1 на 6"


def test_extract_voice_transcript_alternative_keys() -> None:
    assert _extract_voice_transcript(make_voice_message(text="  Приседания 100x5  ")) == "Приседания 100x5"
    assert _extract_voice_transcript(make_voice_message(transcription="Тяга 120x5")) == "Тяга 120x5"


def test_extract_voice_transcript_from_message_extra_and_nested() -> None:
    message = make_voice_message()
    object.__setattr__(
        message,
        "__pydantic_extra__",
        {"voice_transcript": {"transcript": "Жим лёжа 80x6"}},
    )
    assert _extract_voice_transcript(message) == "Жим лёжа 80x6"


def test_extract_voice_transcript_returns_none_when_missing() -> None:
    assert _extract_voice_transcript(make_voice_message()) is None
    assert _extract_voice_transcript(make_voice_message(transcript="   ")) is None


def test_workout_date_uses_application_timezone() -> None:
    # 23:30 UTC 15 декабря — это уже 16 декабря в Москве (UTC+3).
    utc_late = datetime(2026, 12, 15, 23, 30, tzinfo=timezone.utc)
    assert _workout_date(utc_late) == date(2026, 12, 16)
    # 20:59 UTC — ещё 15 декабря по Москве.
    utc_early = datetime(2026, 12, 15, 20, 59, tzinfo=timezone.utc)
    assert _workout_date(utc_early) == date(2026, 12, 15)


def test_workout_date_with_naive_datetime_treats_it_as_utc() -> None:
    naive = datetime(2026, 12, 15, 23, 30)
    assert _workout_date(naive) == date(2026, 12, 16)


def test_split_long_message_keeps_lines_and_limit() -> None:
    lines = [f"Строка {i}: " + "х" * 40 for i in range(120)]
    text = "\n".join(lines)
    chunks = _split_long_message(text, limit=500)
    assert len(chunks) > 1
    assert all(len(chunk) <= 500 for chunk in chunks)
    assert "\n".join(chunks) == text


def test_detect_smalltalk() -> None:
    from app.bot import detect_smalltalk

    assert detect_smalltalk("Привет!") == "greeting"
    assert detect_smalltalk("доброе утро") == "greeting"
    assert detect_smalltalk("Спасибо большое!") == "thanks"
    assert detect_smalltalk("❓ Помощь") == "help"
    assert detect_smalltalk("что ты умеешь?") == "help"
    assert detect_smalltalk("Отмена") == "undo"
    assert detect_smalltalk("удали последнюю тренировку") == "undo"
    assert detect_smalltalk("как дела?") == "how_are_you"
    # Тренировки и команды не перехватываются короткими репликами.
    assert detect_smalltalk("🏐 Волейбол") is None
    assert detect_smalltalk("Зал") is None
    assert detect_smalltalk("Привет, волейбол") is None
    assert detect_smalltalk("Жим лёжа 80x6") is None
    assert detect_smalltalk("/help") is None
    assert detect_smalltalk("") is None
    assert detect_smalltalk(None) is None


def test_main_keyboard_contains_quick_buttons() -> None:
    from app.bot import _main_keyboard

    keyboard = _main_keyboard()
    labels = [button.text for row in keyboard.keyboard for button in row]
    assert "🏐 Волейбол" in labels
    assert "🏋️ Зал" in labels
    assert "🤸 Свой вес" in labels
    assert "❓ Помощь" in labels
    assert keyboard.resize_keyboard is True
    assert keyboard.is_persistent is True


def test_command_text_helpers() -> None:
    from app.bot import _command_text

    assert _command_text("Волейбол", None) == "Волейбол"
    assert _command_text("Волейбол", "  ") == "Волейбол"
    assert _command_text("Зал", "жим лёжа 80x6x3") == "Зал жим лёжа 80x6x3"


def test_format_views_and_mapping_notes() -> None:
    from datetime import date

    from app.bot import _format_views, _mapping_notes
    from app.schemas import ExerciseOut, SetGroupOut, WorkoutOut

    def make_workout(*, kind, label, note, exercises):
        return WorkoutOut(
            id=1,
            performed_on=date(2026, 12, 19),
            source="text",
            raw_text="",
            created_at=datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc),
            kind=kind,
            kind_label=label,
            note=note,
            exercises=exercises,
            total_sets=sum(e.total_sets for e in exercises),
            total_volume_kg=sum(e.total_volume_kg for e in exercises),
        )

    volleyball = make_workout(kind="volleyball", label="Волейбол", note="2 часа", exercises=[])
    bench = make_workout(
        kind="gym",
        label="Зал",
        note=None,
        exercises=[
            ExerciseOut(
                id=1,
                name="Жим лёжа",
                original_name="Жым лежа",
                canonical_exercise_id=1,
                groups=[SetGroupOut(weight_kg=80.0, sets=3, reps=6, volume_kg=1440.0)],
                total_sets=3,
                total_reps=18,
                total_volume_kg=1440.0,
                max_weight_kg=80.0,
            ),
            ExerciseOut(
                id=2,
                name="Подтягивания",
                original_name="Подтягивания",
                canonical_exercise_id=2,
                groups=[SetGroupOut(weight_kg=0.0, sets=3, reps=10, volume_kg=0.0)],
                total_sets=3,
                total_reps=30,
                total_volume_kg=0.0,
                max_weight_kg=0.0,
            ),
        ],
    )
    text = _format_views([volleyball, bench], web_url="")
    assert "✅ Волейбол отмечен на 19.12.2026" in text
    assert "✅ Тренировка сохранена на 19.12.2026" in text
    assert "💬 2 часа" in text
    assert "3 подх. × 10 повт. (свой вес)" in text

    updated = _format_views([bench], web_url="", header="✏️ Тренировка обновлена")
    assert updated.startswith("✏️ Тренировка обновлена\n")

    notes = _mapping_notes([bench, bench])
    assert notes == ["«Жым лежа» → «Жим лёжа»"]
    assert _mapping_notes([volleyball]) == []


def test_parse_message_and_parsed_workout_kinds_are_wired() -> None:
    from datetime import date

    from app.bot import _workout_date
    from app.message_parser import parse_message

    today = _workout_date(datetime(2026, 12, 15, 23, 30, tzinfo=timezone.utc))
    assert today == date(2026, 12, 16)
    result = parse_message("Вчера волейбол, сегодня зал: жим лёжа 80x6x3", today=today)
    assert [(w.parsed.kind, w.performed_on) for w in result.workouts] == [
        ("volleyball", date(2026, 12, 15)),
        ("gym", date(2026, 12, 16)),
    ]


def test_split_long_message_hard_splits_oversized_line() -> None:
    line = "х" * 1100
    chunks = _split_long_message(line, limit=500)
    assert [len(chunk) for chunk in chunks] == [500, 500, 100]
    assert "".join(chunks) == line
