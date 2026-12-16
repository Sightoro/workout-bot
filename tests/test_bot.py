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
