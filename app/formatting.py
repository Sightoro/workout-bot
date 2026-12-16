from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from app.parser import ParsedWorkout, WorkoutParseError
from app.schemas import WorkoutOut

__all__ = [
    "build_help_text",
    "format_group_brief",
    "format_saved_workout",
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


def format_group_brief(weight_kg: Decimal | float, sets: int, reps: int) -> str:
    return f"{format_weight_ru(weight_kg)} кг × {sets} подх. × {reps} повт."


def format_saved_workout(
    parsed: ParsedWorkout | WorkoutOut,
    performed_on: date,
    *,
    web_url: str = "",
) -> str:
    """Ответ бота после сохранения.

    Принимает и результат парсера (`ParsedWorkout`), и сохранённую тренировку
    из API (`WorkoutOut`) — во втором случае названия уже канонизированы.
    """

    lines: list[str] = [f"✅ Тренировка сохранена на {performed_on.strftime('%d.%m.%Y')}", ""]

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
    lines.append(
        "Итого: "
        f"{exercises_count} {_plural_ru(exercises_count, 'упражнение', 'упражнения', 'упражнений')} · "
        f"{total_sets} {_plural_ru(total_sets, 'подход', 'подхода', 'подходов')} · "
        f"{_group_digits(total_volume)} кг"
    )

    if web_url:
        lines.append(f"🌐 Дневник: {web_url}")
    return "\n".join(lines).strip()


def format_parse_error(exc: WorkoutParseError) -> str:
    return (
        f"Не получилось разобрать тренировку.\n\n{exc}\n\n"
        "Пример: «Жим лёжа 80 на 1 на 6, затем 90 на 2 по 3».\n"
        "Подсказка по форматам — /help"
    )


def build_help_text(*, web_url: str = "") -> str:
    text = """🏋️ <b>Подход</b> — дневник тренировок

Пришлите текст тренировки — я найду упражнения, вес, подходы и повторения и сохраню их в дневник.

<b>Примеры:</b>
• Жим лёжа 80x6
• Жим лёжа 80 на 1 на 6, затем 90 на 2 по 3
• Приседания 100x5x5
• Тяга 120 кг 3 подхода по 5 повторений

<b>Как понимаются записи:</b>
• <code>80x6x3</code> — 80 кг × 6 повторений × 3 подхода
• <code>80x6 по 3</code> — 80 кг, 3 подхода по 6 повторений
• <code>80 3x6</code> — 80 кг, 3 подхода по 6 повторений
• <code>80 на 1 на 6</code> и <code>90 на 2 по 3</code> — вес × подходы × повторения
• <code>80 кг 3 подхода по 6 повторений</code> — можно и словами
• <code>80 3 6</code> — 80 кг, 3 подхода, 6 повторений

Один и тот же вес необязательно повторять ровно: пишите все блоки подряд, и они попадут в одну запись упражнения. Например: <code>Жим лёжа 80 на 1 на 6, затем 90 на 2 по 3</code>.

Несколько упражнений можно разделять переносом строки, запятой, точкой с запятой или просто писать название следующего упражнения.

🧠 Названия упражнений распознаются с учётом опечаток и синонимов: «жым лежа», «жим штанги лёжа» и «жим лёжа» попадут в одно упражнение «Жим лёжа», а «румынская» и «становая» останутся разными.

🎙 Голосовые сообщения: если Telegram передал расшифровку голосового текстом, просто отправьте голосовое. Если расшифровки нет — пришлите текст."""
    if web_url:
        text += f"\n\n🌐 <b>Дневник:</b> {web_url}"
    return text
