from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from app.kinds import BODYWEIGHT, GYM, VOLLEYBALL, get_kind_info
from app.parser import ParsedWorkout, WorkoutParseError
from app.schemas import WorkoutOut

__all__ = [
    "build_help_text",
    "format_group_brief",
    "format_saved_workout",
    "format_unknown_message",
    "format_weight_ru",
]


def _plural_ru(number: int, one: str, few: str, many: str) -> str:
    number = abs(number)
    if number % 10 == 1 and number % 100 != 11:
        return one
    if number % 10 in (2, 3, 4) and number % 100 not in (12, 13, 14):
        return few
    return many


def _group_digits(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def format_weight_ru(value: Decimal | float | int) -> str:
    """80.00 -> «80», 82.50 -> «82,5»."""

    decimal_value = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if decimal_value == decimal_value.to_integral_value():
        return str(int(decimal_value))
    text = format(decimal_value.normalize(), "f")
    return text.replace(".", ",")


def format_group_brief(weight_kg: Decimal | float | int, sets: int, reps: int) -> str:
    weight = Decimal(str(weight_kg)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if weight <= 0:
        return f"{sets} подх. × {reps} повт. (свой вес)"
    return f"{format_weight_ru(weight)} кг × {sets} подх. × {reps} повт."


def _format_header(kind: str, performed_on: date, *, has_exercises: bool, header: str | None) -> str:
    if header is not None:
        return header
    day = performed_on.strftime("%d.%m.%Y")
    if has_exercises:
        return f"✅ Тренировка сохранена на {day}"
    if kind == VOLLEYBALL:
        return f"✅ Волейбол отмечен на {day}"
    if kind == BODYWEIGHT:
        return f"✅ Тренировка с собственным весом отмечена на {day}"
    return f"✅ Тренировка в зале отмечена на {day}"


def format_saved_workout(
    parsed: ParsedWorkout | WorkoutOut,
    performed_on: date,
    *,
    web_url: str = "",
    header: str | None = None,
) -> str:
    """Ответ бота после сохранения одной тренировки.

    Принимает и результат парсера (`ParsedWorkout`), и сохранённую тренировку
    из API (`WorkoutOut`) — во втором случае названия уже канонизированы.
    """

    info = get_kind_info(getattr(parsed, "kind", GYM))
    note = getattr(parsed, "note", None)
    has_exercises = bool(parsed.exercises)

    lines: list[str] = [
        _format_header(info.code, performed_on, has_exercises=has_exercises, header=header),
        "",
    ]

    if not has_exercises:
        # Тренировка-отметка: «Волейбол», «Зал», «С собственным весом».
        lines.append(f"{info.symbol} {info.label}")
        if note:
            lines.append(f"💬 {note}")
        if web_url:
            lines.append("")
            lines.append(f"🌐 Дневник: {web_url}")
        return "\n".join(lines).strip()

    kind_line = f"{info.symbol} {info.title}"
    if note:
        kind_line += f" · {note}"
    lines.append(kind_line)

    for exercise in parsed.exercises:
        lines.append(exercise.name)
        for group in exercise.groups:
            lines.append(
                "  • " + format_group_brief(group.weight_kg, group.sets, group.reps)
            )
        lines.append("")

    exercises_count = len(parsed.exercises)
    total_sets = parsed.total_sets
    total_volume_decimal = Decimal(str(parsed.total_volume_kg))
    total_volume = int(total_volume_decimal.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    summary = (
        "Итого: "
        f"{exercises_count} {_plural_ru(exercises_count, 'упражнение', 'упражнения', 'упражнений')} · "
        f"{total_sets} {_plural_ru(total_sets, 'подход', 'подхода', 'подходов')} · "
    )
    if total_volume_decimal <= 0:
        summary += "свой вес"
    else:
        summary += f"{_group_digits(total_volume)} кг"
    lines.append(summary)

    if web_url:
        lines.append(f"🌐 Дневник: {web_url}")
    return "\n".join(lines).strip()


def format_parse_error(exc: WorkoutParseError) -> str:
    return (
        f"Не получилось разобрать тренировку.\n\n{exc}\n\n"
        "Пример: «Жим лёжа 80 на 1 на 6, затем 90 на 2 по 3».\n"
        "Подсказка по форматам — /help"
    )


def format_unknown_message(errors: list[str] | None = None) -> str:
    """Подсказка, если сообщение не распознано как тренировка."""

    lines: list[str] = ["🤔 Не получилось понять сообщение как тренировку."]
    if errors:
        lines.append("")
        for error in errors:
            lines.append(f"• {error}")
    lines.extend(
        [
            "",
            "Что можно прислать:",
            "• «Волейбол» или «Волейбол 2 часа» — просто отметить игру",
            "• «Зал: жим лёжа 80x6x3, приседания 100x5x5»",
            "• «С собственным весом: подтягивания 3x10, отжимания 3x15»",
            "• «Вчера волейбол, сегодня зал» — с датой",
            "",
            "Подсказка по всем форматам — /help",
        ]
    )
    return "\n".join(lines)


def format_undo_result(kind: str, performed_on: date, *, has_exercises: bool, note: str | None) -> str:
    """Короткое описание удалённой тренировки для ответа на /undo."""

    info = get_kind_info(kind)
    day = performed_on.strftime("%d.%m.%Y")
    if has_exercises:
        description = f"{info.symbol} {info.title}"
    else:
        description = f"{info.symbol} {info.label}"
    if note:
        description += f" · {note}"
    return f"↩️ Удалил последнюю тренировку: {description} ({day})"


def build_help_text(*, web_url: str = "") -> str:
    text = """🏋️ <b>Подход</b> — дневник тренировок

Пришлите тренировку текстом — я найду упражнения, вес, подходы и повторения и сохраню всё в дневник. А волейбол, зал или тренировку с собственным весом можно просто отметить одним словом.

<b>Просто отметить:</b>
• <code>Волейбол</code> · <code>Волейбол 2 часа</code>
• <code>Зал</code> · <code>Зал, спина</code>
• <code>С собственным весом</code> · <code>Вчера воркаут</code>
• <code>Вчера волейбол, сегодня зал</code> — несколько тренировок и даты

<b>Зал и упражнения с весом:</b>
• Жим лёжа 80x6
• Жим лёжа 80 на 1 на 6, затем 90 на 2 по 3
• Приседания 100x5x5
• Тяга 120 кг 3 подхода по 5 повторений
• Зал: жим лёжа 80x6x3, подтягивания 3x10, планка 3x60
• 12.03.2025 зал: жим лёжа 80x6x3 — задним числом

<b>С собственным весом</b> (вес не нужен, пишите подходы × повторы):
• С собственным весом: подтягивания 3x10, отжимания 3x15
• Отжимания 3 подхода по 15, планка 3x60
• В зале можно смешивать: <code>Зал: жим 80x6x3, подтягивания 3x10</code>

<b>Как понимаются записи с весом:</b>
• <code>80x6x3</code> — 80 кг × 6 повторений × 3 подхода
• <code>80x6 по 3</code> — 80 кг, 3 подхода по 6 повторений
• <code>80 3x6</code> — 80 кг, 3 подхода по 6 повторений
• <code>80 на 1 на 6</code> и <code>90 на 2 по 3</code> — вес × подходы × повторения
• <code>80 кг 3 подхода по 6 повторений</code> — можно и словами
• <code>80 3 6</code> — 80 кг, 3 подхода, 6 повторений

Один и тот же вес необязательно повторять ровно: пишите все блоки подряд, и они попадут в одну запись упражнения. Например: <code>Жим лёжа 80 на 1 на 6, затем 90 на 2 по 3</code>.

Несколько упражнений можно разделять переносом строки, запятой, точкой с запятой или просто писать название следующего упражнения.

🧠 Названия упражнений распознаются с учётом опечаток и синонимов: «жым лежа», «жим штанги лёжа» и «жим лёжа» попадут в одно упражнение «Жим лёжа», а «румынская» и «становая» останутся разными.

📅 Даты (в том числе задним числом): <code>сегодня</code>, <code>вчера</code>, <code>позавчера</code>, <code>3 дня назад</code>, <code>неделю назад</code>, <code>15.12</code>, <code>15.12.2025</code>, <code>2025-12-15</code>, <code>15 декабря 2025</code>, <code>1-го декабря</code>. Без даты тренировка записывается на день отправки сообщения; будущие даты не принимаются.

✏️ Ошиблись в сообщении? Просто исправьте его в Telegram — тренировка обновится. Или удалите последнюю командой /undo.

<b>Команды:</b> /start · /help · /volleyball · /gym · /bodyweight · /undo

🎙 Голосовые сообщения: если Telegram передал расшифровку голосового текстом, просто отправьте голосовое. Если расшифровки нет — пришлите текст."""
    if web_url:
        text += f"\n\n🌐 <b>Дневник:</b> {web_url}"
    return text
