"""Разбор свободного сообщения пользователя в список тренировок.

Слой над парсером упражнений, который понимает:

* простые отметки видов тренировок: «Волейбол», «Зал», «С собственным весом»;
* заметки к отметкам: «Волейбол 2 часа», «Зал, спина»;
* обычные записи с упражнениями, в том числе смешанные
  («Зал: жим лёжа 80x6x3, подтягивания 3x10»);
* несколько тренировок в одном сообщении: «Вчера волейбол, сегодня зал»;
* даты (в том числе задним числом): «сегодня», «вчера», «позавчера»,
  «3 дня назад», «неделю назад», «15.12», «15.12.2025», «2025-12-15»,
  «15 декабря 2025», «1-го декабря». Будущие даты отклоняются с пояснением.

Модуль детерминированный и не обращается к сети/БД — его легко тестировать.
"""

from __future__ import annotations

import calendar as calendar_module
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.kinds import (
    BODYWEIGHT,
    GYM,
    VOLLEYBALL,
    KindMention,
    find_kind_mentions,
    get_kind_info,
    normalize_for_matching,
)
from app.parser import ParsedWorkout, WorkoutParseError, parse_workout

__all__ = [
    "DateMention",
    "MessageParseResult",
    "ParsedMessageWorkout",
    "find_date_mentions",
    "parse_message",
]


@dataclass(frozen=True)
class ParsedMessageWorkout:
    parsed: ParsedWorkout
    performed_on: date


@dataclass
class MessageParseResult:
    workouts: list[ParsedMessageWorkout] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.workouts


# ---------------------------------------------------------------------------
# Даты в сообщении
# ---------------------------------------------------------------------------

_MONTH_BY_KEY = {
    "янв": 1,
    "фев": 2,
    "мар": 3,
    "апр": 4,
    "май": 5,
    "мая": 5,
    "июн": 6,
    "июл": 7,
    "авг": 8,
    "сен": 9,
    "окт": 10,
    "ноя": 11,
    "дек": 12,
}

_RELATIVE_DATE_RE = re.compile(
    r"(?<![\w])(?P<word>сегодня|вчера|позавчера|завтра|послезавтра)(?![\w])",
    re.IGNORECASE,
)

# 15.12, 15/12, 15.12.2025, 15.12.25
_NUMERIC_DATE_RE = re.compile(
    r"(?<![\w.,])(?P<day>\d{1,2})[./](?P<month>\d{1,2})(?:[./](?P<year>\d{2,4}))?"
    r"(?![\w.,])(?![xх*×·])"
)

# 2025-12-15
_ISO_DATE_RE = re.compile(
    r"(?<![\w-])(?P<year>(?:19|20|21)\d{2})-(?P<month>\d{1,2})-(?P<day>\d{1,2})(?![\w-])"
)

_WORD_MONTHS = (
    r"январ[ья]|янв\.?|феврал[ья]|февр?\.?|март[а]?|мар\.?|апрел[ья]|апр\.?|"
    r"мая|май|июн[ья]?|июл[ья]?|август[а]?|авг\.?|сентябр[ья]|сент?\.?|"
    r"октябр[ья]|окт\.?|ноябр[ья]|нояб?\.?|декабр[ья]|дек\.?"
)

# 15 декабря 2025, 1-го декабря, 5 мая
_WORD_DATE_RE = re.compile(
    rf"(?<![\w.,])(?P<day>\d{{1,2}})(?:-(?:го|е|ое))?\s+(?P<month>{_WORD_MONTHS})"
    rf"(?:\s+(?P<year>\d{{4}})(?:\s*г\.?)?)?(?![\w])",
    re.IGNORECASE,
)

# «1.5 часа» или «2.5 км» — это длительность/дистанция, а не дата 1 мая.
_DURATION_AFTER_NUMBER_RE = re.compile(
    r"^\s*(?:час|ч\b|ч\.|мин|м\b|сек|кг|км|км/ч|г\b|гр\b|л\b|мл\b|шт|раз|повт|подход|кругов|парт|очк|балл)",
    re.IGNORECASE,
)

# «3 дня назад», «неделю назад», «два месяца тому назад» — заполнение задним числом.
_REL_NUMBER_WORDS = {
    "один": 1, "одну": 1, "одна": 1, "два": 2, "две": 2, "пару": 2,
    "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
    "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12,
    "двадцать": 20, "тридцать": 30,
}
_REL_NUM = r"(?:\d{1,4}|" + "|".join(
    sorted((re.escape(word) for word in _REL_NUMBER_WORDS), key=len, reverse=True)
) + r")"

_RELATIVE_OFFSET_PATTERNS: tuple[tuple[re.Pattern[str], str, int | None], ...] = (
    (
        re.compile(
            rf"(?<![\w])(?P<num>{_REL_NUM})\s+(?:день|дня|дней)\s+(?:тому\s+)?назад(?![\w])",
            re.IGNORECASE,
        ),
        "days",
        None,
    ),
    (
        re.compile(
            rf"(?<![\w])(?P<num>{_REL_NUM})\s+(?:неделю|недели|недель)\s+(?:тому\s+)?назад(?![\w])",
            re.IGNORECASE,
        ),
        "weeks",
        None,
    ),
    (
        re.compile(
            rf"(?<![\w])(?P<num>{_REL_NUM})\s+(?:месяц|месяца|месяцев)\s+(?:тому\s+)?назад(?![\w])",
            re.IGNORECASE,
        ),
        "months",
        None,
    ),
    (
        re.compile(
            rf"(?<![\w])(?P<num>{_REL_NUM})\s+(?:год|года|лет)\s+(?:тому\s+)?назад(?![\w])",
            re.IGNORECASE,
        ),
        "years",
        None,
    ),
    # Варианты без числа: «день назад», «неделю назад», «месяц назад», «год назад».
    (re.compile(r"(?<![\w])день\s+(?:тому\s+)?назад(?![\w])", re.IGNORECASE), "days", 1),
    (re.compile(r"(?<![\w])неделю\s+(?:тому\s+)?назад(?![\w])", re.IGNORECASE), "weeks", 1),
    (re.compile(r"(?<![\w])месяц\s+(?:тому\s+)?назад(?![\w])", re.IGNORECASE), "months", 1),
    (re.compile(r"(?<![\w])год\s+(?:тому\s+)?назад(?![\w])", re.IGNORECASE), "years", 1),
)


@dataclass(frozen=True)
class DateMention:
    start: int
    end: int
    value: date


def _shift_months(day: date, months: int) -> date:
    """Сдвигает дату на N календарных месяцев назад (день обрезается по месяцу)."""

    total = day.year * 12 + (day.month - 1) - months
    year, month_index = divmod(total, 12)
    month = month_index + 1
    last_day = calendar_module.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def _resolve_date_full(
    day: int,
    month: int,
    year: int | None,
    *,
    today: date,
) -> tuple[date | None, bool]:
    """Возвращает (дата, is_future). Для некорректной даты — (None, False)."""

    if not 1 <= month <= 12 or day < 1 or day > 31:
        return None, False
    explicit_year = year is not None
    if year is None:
        candidate_year = today.year
    else:
        if year < 100:
            year += 2000
        if not 2000 <= year <= 2100:
            return None, False
        candidate_year = year
    try:
        result = date(candidate_year, month, day)
    except ValueError:
        return None, False
    if result > today:
        if explicit_year:
            # Явно указанная будущая дата — не принимаем как тренировку.
            return result, True
        # «15 декабря» в январе — это прошлый год.
        try:
            result = date(candidate_year - 1, month, day)
        except ValueError:
            return None, False
        if result > today:
            return None, False
    return result, False


def _parse_relative_amount(raw: str | None) -> int | None:
    if raw is None:
        return None
    value = raw.lower().strip()
    if value.isdigit():
        return int(value)
    return _REL_NUMBER_WORDS.get(value)


def _relative_offset_date(today: date, unit: str, amount: int) -> date | None:
    if unit == "days":
        if not 1 <= amount <= 3660:
            return None
        return today - timedelta(days=amount)
    if unit == "weeks":
        if not 1 <= amount <= 520:
            return None
        return today - timedelta(weeks=amount)
    if unit == "months":
        if not 1 <= amount <= 240:
            return None
        return _shift_months(today, amount)
    if unit == "years":
        if not 1 <= amount <= 50:
            return None
        return _shift_months(today, amount * 12)
    return None


def _parse_word_month(raw_month: str) -> int:
    value = raw_month.lower().strip(".")
    key = value[:3] if value[:3] in _MONTH_BY_KEY else value[:4]
    month = _MONTH_BY_KEY.get(key, 0)
    if value == "мая":
        month = 5
    return month


def _collect_date_mentions(
    text: str,
    *,
    today: date,
) -> tuple[list[DateMention], list[DateMention]]:
    """Возвращает (прошедшие/сегодняшние даты, будущие даты)."""

    if not text:
        return [], []
    candidates: list[tuple[DateMention, bool]] = []

    for match in _RELATIVE_DATE_RE.finditer(text):
        word = match.group("word").lower()
        if word == "сегодня":
            value, is_future = today, False
        elif word == "вчера":
            value, is_future = today - timedelta(days=1), False
        elif word == "позавчера":
            value, is_future = today - timedelta(days=2), False
        elif word == "завтра":
            value, is_future = today + timedelta(days=1), True
        else:  # послезавтра
            value, is_future = today + timedelta(days=2), True
        candidates.append(
            (DateMention(start=match.start(), end=match.end(), value=value), is_future)
        )

    for match in _ISO_DATE_RE.finditer(text):
        value, is_future = _resolve_date_full(
            int(match.group("day")),
            int(match.group("month")),
            int(match.group("year")),
            today=today,
        )
        if value is not None:
            candidates.append(
                (DateMention(start=match.start(), end=match.end(), value=value), is_future)
            )

    for regex in (_NUMERIC_DATE_RE, _WORD_DATE_RE):
        for match in regex.finditer(text):
            raw_month = match.group("month").lower().strip(".")
            if raw_month.isdigit():
                month = int(raw_month)
            else:
                month = _parse_word_month(raw_month)
            raw_year = match.group("year")
            if raw_year is None and _DURATION_AFTER_NUMBER_RE.match(text[match.end():]):
                # «1.5 часа» — это длительность, а не 1 мая.
                continue
            year = int(raw_year) if raw_year else None
            value, is_future = _resolve_date_full(
                int(match.group("day")),
                month,
                year,
                today=today,
            )
            if value is not None:
                candidates.append(
                    (DateMention(start=match.start(), end=match.end(), value=value), is_future)
                )

    for regex, unit, default_amount in _RELATIVE_OFFSET_PATTERNS:
        for match in regex.finditer(text):
            groups = match.groupdict()
            amount = _parse_relative_amount(groups.get("num")) if groups.get("num") else default_amount
            if amount is None:
                continue
            value = _relative_offset_date(today, unit, amount)
            if value is None or value > today:
                continue
            candidates.append(
                (DateMention(start=match.start(), end=match.end(), value=value), False)
            )

    candidates.sort(key=lambda item: (item[0].start, -(item[0].end - item[0].start)))
    valid: list[DateMention] = []
    future: list[DateMention] = []
    last_end = -1
    for mention, is_future in candidates:
        if mention.start < last_end:
            continue
        last_end = mention.end
        (future if is_future else valid).append(mention)
    valid.sort(key=lambda item: item.start)
    future.sort(key=lambda item: item.start)
    return valid, future


def find_date_mentions(text: str, *, today: date) -> list[DateMention]:
    """Находит в тексте даты тренировки («вчера», «3 дня назад», «15.12.2025»).

    Возвращает только даты не позже ``today``; будущие даты обрабатываются
    отдельно в ``parse_message`` (с понятной ошибкой).
    """

    valid, _future = _collect_date_mentions(text, today=today)
    return valid


# ---------------------------------------------------------------------------
# Чистка текста от служебных слов вокруг упоминаний видов/дат
# ---------------------------------------------------------------------------

_EDGE_PUNCT = " \t\n-—–:;,.!?()[]{}\"'«»„“”•·*+…/\\|"

# Заполнители в начале фрагмента перед упражнениями/заметкой.
_LEADING_FILLER_PHRASES: tuple[str, ...] = (
    "доброе утро",
    "добрый день",
    "добрый вечер",
    "доброй ночи",
    "здравствуйте",
    "здравствуй",
    "привет",
    "приветик",
    "тренировка была",
    "тренировку провел",
    "тренировку провела",
    "общефизическая подготовка",
    "играл в",
    "играла в",
    "играли в",
    "поиграл в",
    "поиграла в",
    "поиграли в",
    "потренировался",
    "потренировалась",
    "потренировались",
    "позанимался",
    "позанималась",
    "позанимались",
    "занимался",
    "занималась",
    "занимались",
    "тренировка",
    "тренировки",
    "тренировку",
    "тренировке",
    "занятие",
    "занятия",
    "сходила",
    "сходили",
    "сходил",
    "ходила",
    "ходили",
    "ходил",
    "пошла",
    "пошли",
    "пошел",
    "сделала",
    "сделали",
    "сделал",
    "выполнила",
    "выполнили",
    "выполнил",
    "провела",
    "провели",
    "провел",
    "устроила",
    "устроили",
    "устроил",
    "поиграла",
    "поиграли",
    "поиграл",
    "играла",
    "играли",
    "играл",
    "игра",
    "матч",
    "была",
    "были",
    "было",
    "был",
    "начала",
    "начали",
    "начал",
    "первое",
    "первым",
    "сегодня",
    "вчера",
    "позавчера",
    "также",
    "затем",
    "потом",
    "далее",
    "после",
    "этого",
    "плюс",
    "еще",
    "ещё",
    "ну",
    "вот",
    "так",
    "и",
    "а",
    "но",
    "я",
    "мы",
)

_TRAILING_CONNECTORS: tuple[str, ...] = (
    "спасибо",
    "благодарю",
    "пожалуйста",
    "после",
    "этого",
    "затем",
    "потом",
    "далее",
    "также",
    "плюс",
    "еще",
    "ещё",
    "и",
    "а",
    "но",
)

_TRAILING_PREPOSITIONS: tuple[str, ...] = (
    "в",
    "во",
    "на",
    "с",
    "со",
    "из",
    "за",
    "к",
    "по",
    "о",
    "об",
)

# Предлог, оставшийся прямо перед знаком препинания: «Тренировка в : жим…».
_ORPHAN_PREPOSITION_RE = re.compile(
    r"^(?:в|во|на|с|со|из|за|к|по|о|об)\s*(?=[:;,.!?—–-])",
    re.IGNORECASE,
)

_WORD_RE = re.compile(r"[a-zа-я0-9]+", re.IGNORECASE)


def _strip_edge(text: str) -> str:
    return text.strip(_EDGE_PUNCT)


def _normalize_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _strip_leading_words(text: str, phrases: list[str] | tuple[str, ...]) -> str:
    """Снимает ведущие служебные слова/фразы (фразы отсортированы по длине)."""

    current = text
    changed = True
    while changed and current:
        changed = False
        low = normalize_for_matching(current)
        for phrase in phrases:
            probe = normalize_for_matching(phrase)
            if not low.startswith(probe):
                continue
            rest = low[len(probe):]
            if rest and (rest[0].isalnum() or rest[0] == "_"):
                continue
            current = _strip_edge(current[len(probe):])
            current = _normalize_spaces(current)
            changed = True
            break
    return current


def _strip_trailing_words(text: str, words: list[str] | tuple[str, ...]) -> str:
    current = text
    changed = True
    while changed and current:
        changed = False
        low = normalize_for_matching(current)
        for word in words:
            probe = normalize_for_matching(word)
            if not low.endswith(probe):
                continue
            before = low[: len(low) - len(probe)]
            if before and (before[-1].isalnum() or before[-1] == "_"):
                continue
            current = _strip_edge(current[: len(current) - len(probe)])
            current = _normalize_spaces(current)
            changed = True
            break
    return current


_LEADING_FILLERS_SORTED: tuple[str, ...] = tuple(
    sorted(_LEADING_FILLER_PHRASES, key=len, reverse=True)
)
_TRAILING_EXERCISE_WORDS: tuple[str, ...] = tuple(
    sorted(_TRAILING_CONNECTORS + _TRAILING_PREPOSITIONS, key=len, reverse=True)
)
_TRAILING_NOTE_WORDS: tuple[str, ...] = tuple(
    sorted(_TRAILING_CONNECTORS + _TRAILING_PREPOSITIONS, key=len, reverse=True)
)


def _clean_exercise_text(parts: list[str]) -> str:
    text = _normalize_spaces("".join(parts))
    text = _strip_edge(text)
    # Несколько проходов: сначала заполнители, затем осиротевший предлог.
    for _ in range(8):
        before = text
        text = _strip_leading_words(text, _LEADING_FILLERS_SORTED)
        text = _ORPHAN_PREPOSITION_RE.sub("", text)
        text = _strip_edge(text)
        if text == before:
            break
    text = _strip_trailing_words(text, _TRAILING_EXERCISE_WORDS)
    return _strip_edge(_normalize_spaces(text))


def _clean_note(parts: list[str], *, max_length: int = 500) -> str | None:
    text = _normalize_spaces("".join(parts))
    text = _strip_edge(text)
    for _ in range(8):
        before = text
        text = _strip_leading_words(text, _LEADING_FILLERS_SORTED)
        text = _ORPHAN_PREPOSITION_RE.sub("", text)
        text = _strip_edge(text)
        if text == before:
            break
    text = _strip_trailing_words(text, _TRAILING_NOTE_WORDS)
    text = _strip_edge(_normalize_spaces(text))
    if not text:
        return None
    if len(text) > max_length:
        text = text[: max_length - 1].rstrip() + "…"
    return text


def _has_meaningful_text(parts: list[str]) -> bool:
    joined = normalize_for_matching("".join(parts))
    words = _WORD_RE.findall(joined)
    return bool(words)


_EXERCISE_LIKE_RE = re.compile(
    r"\d+\s*(?:[xх*×·]\s*\d+|(?:на|по|подхода\w*|подход\w*|повтор\w*|раз)\s*\d+)",
    re.IGNORECASE,
)


def _looks_like_exercises(parts: list[str]) -> bool:
    return bool(_EXERCISE_LIKE_RE.search("".join(parts)))


# ---------------------------------------------------------------------------
# Разбиение сообщения на тренировки
# ---------------------------------------------------------------------------


@dataclass
class _Chunk:
    kind: str | None
    date: date
    parts: list[str] = field(default_factory=list)
    # Тренировка относится к будущей дате — не сохраняем, показываем ошибку.
    blocked: bool = False
    # Дата была явно указана в сообщении (нужно, чтобы отличить
    # «Зал, вчера жим 80x6» от «3 дня назад зал, вчера отжимания 3x15»).
    has_explicit_date: bool = False


def _is_leading_date(text: str, start: int) -> bool:
    """Дата «ведёт» следующую часть («вчера волейбол», «, сегодня зал»)."""

    index = start - 1
    while index >= 0 and text[index].isspace():
        index -= 1
    if index < 0:
        return True
    char = text[index]
    if not (char.isalnum() or char == "_"):
        return True
    # «и вчера зал» — связка перед датой тоже считается ведущей.
    word_end = index + 1
    word_start = index
    while word_start > 0 and (text[word_start - 1].isalnum() or text[word_start - 1] == "_"):
        word_start -= 1
    word = normalize_for_matching(text[word_start:word_end])
    return word in {"и", "а", "плюс", "затем", "потом", "далее"}


def _build_chunks(
    text: str,
    kind_mentions: list[KindMention],
    date_mentions: list[DateMention],
    *,
    today: date,
    future_date_mentions: list[DateMention] | None = None,
) -> list[_Chunk]:
    events: list[tuple[int, int, str, object]] = []
    for mention in kind_mentions:
        events.append((mention.start, 0, "kind", mention))
    for mention in date_mentions:
        events.append((mention.start, 1, "date", mention))
    for mention in future_date_mentions or []:
        events.append((mention.start, 2, "future", mention))
    events.sort(key=lambda item: (item[0], item[1]))

    chunks: list[_Chunk] = []
    current: _Chunk | None = None
    current_date: date = today
    pos = 0

    def new_chunk(kind: str | None) -> _Chunk:
        nonlocal current
        current = _Chunk(kind=kind, date=current_date)
        return current

    for event_index, (start, _order, event_type, payload) in enumerate(events):
        between = text[pos:start]

        if event_type == "kind":
            mention = payload
            assert isinstance(mention, KindMention)
            if current is None:
                if (
                    mention.kind in (VOLLEYBALL, BODYWEIGHT)
                    and _looks_like_exercises([between])
                ):
                    # «Жим 80x6, волейбол»: перед упоминанием вида уже есть
                    # полноценная тренировка — сохраняем её отдельно.
                    pending = _Chunk(kind=None, date=current_date, parts=[between])
                    chunks.append(pending)
                    new_chunk(mention.kind)
                else:
                    new_chunk(mention.kind).parts.append(between)
            elif current.kind is None:
                split_pending = (
                    mention.kind in (VOLLEYBALL, BODYWEIGHT)
                    and _looks_like_exercises(current.parts + [between])
                )
                if split_pending:
                    # «Жим 80x6, волейбол» — это две тренировки, а не заметка
                    # к волейболу. А «2 часа волейбол» остаётся заметкой.
                    current.parts.append(between)
                    chunks.append(current)
                    new_chunk(mention.kind)
                else:
                    current.parts.append(between)
                    current.kind = mention.kind
            elif current.kind == mention.kind and current.date == current_date:
                # Повтор того же вида в том же сообщении («С собственным весом:
                # без инвентаря», «Зал: жим…, зал: приседания…») — это одна
                # тренировка, а не две. Упоминание просто убираем.
                current.parts.append(between)
            else:
                current.parts.append(between)
                chunks.append(current)
                new_chunk(mention.kind)
        elif event_type == "future":
            # Будущая дата: помечаем фрагмент как заблокированный, ошибку
            # пользователю покажем в parse_message.
            is_leading = _is_leading_date(text, start)
            if current is None:
                current = new_chunk(None)
                current.parts.append(between)
            elif is_leading and (
                current.kind is not None
                or _has_meaningful_text(current.parts + [between])
            ):
                current.parts.append(between)
                chunks.append(current)
                current = new_chunk(None)
            else:
                current.parts.append(between)
            current.blocked = True
        else:
            mention_d = payload
            assert isinstance(mention_d, DateMention)
            is_leading = _is_leading_date(text, start)
            if is_leading:
                # Уточняем роль даты. «Волейбол, вчера» или «Зал, вчера жим 80x6» —
                # дата относится к текущей тренировке, а не начинает новую.
                # «Вчера жим 80x6, сегодня приседания» — наоборот, начинает новую.
                next_type = (
                    events[event_index + 1][2] if event_index + 1 < len(events) else None
                )
                next_start = (
                    events[event_index + 1][0] if event_index + 1 < len(events) else len(text)
                )
                tail_after = text[mention_d.end:next_start]
                if next_type is None:
                    if current is not None and current.kind is not None:
                        # Если у текущей тренировки уже есть своя дата, а после
                        # новой даты идут упражнения — это следующая тренировка
                        # («3 дня назад зал, вчера отжимания 3x15»). Иначе дата
                        # относится к текущей («Зал, вчера жим 80x6», «Волейбол, вчера»).
                        is_leading = bool(
                            current.has_explicit_date and _looks_like_exercises([tail_after])
                        )
                    else:
                        is_leading = _has_meaningful_text([tail_after]) or _looks_like_exercises(
                            [tail_after]
                        )
            if is_leading:
                if current is not None and (
                    current.kind is not None or _has_meaningful_text(current.parts + [between])
                ):
                    current.parts.append(between)
                    chunks.append(current)
                    current = None
                elif current is not None:
                    # Подряд идущие ведущие даты без текста между ними:
                    # «Вчера, сегодня волейбол» — побеждает последняя.
                    current.parts.append(between)
                current_date = mention_d.value
                if current is None:
                    new_chunk(None)
                assert current is not None
                current.date = current_date
                current.has_explicit_date = True
            else:
                if current is None:
                    new_chunk(None)
                    assert current is not None
                current.parts.append(between)
                current.date = mention_d.value
                current.has_explicit_date = True
                current_date = mention_d.value

        pos = payload.end  # type: ignore[union-attr]

    tail = text[pos:]
    if current is None:
        if _has_meaningful_text([tail]) or _looks_like_exercises([tail]):
            new_chunk(None)
            assert current is not None
            current.parts.append(tail)
    else:
        current.parts.append(tail)

    if current is not None and (current.kind is not None or _has_meaningful_text(current.parts)):
        chunks.append(current)

    return chunks


# ---------------------------------------------------------------------------
# Превращение фрагментов в тренировки
# ---------------------------------------------------------------------------


def _invalid_block_error(exc: WorkoutParseError) -> bool:
    return str(exc).startswith("Не удалось найти корректные подходы")


def _short_fragment(text: str, limit: int = 80) -> str:
    text = _normalize_spaces(text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _marker_workout(kind: str, note: str | None) -> ParsedWorkout:
    info = get_kind_info(kind)
    normalized = note or info.label
    return ParsedWorkout(
        exercises=[],
        normalized_text=normalized,
        warnings=[],
        kind=kind,
        note=note,
    )


def _process_chunk(chunk: _Chunk, result: MessageParseResult) -> None:
    if chunk.blocked:
        return
    if chunk.kind is None:
        exercise_text = _clean_exercise_text(chunk.parts)
        if not exercise_text:
            return
        try:
            parsed = parse_workout(exercise_text, mode="auto")
        except WorkoutParseError as exc:
            if _invalid_block_error(exc):
                result.errors.append(str(exc))
            else:
                result.errors.append(
                    f"Не понял фрагмент «{_short_fragment(exercise_text)}»: "
                    "не нашёл упражнений с подходами и повторениями."
                )
            return
        if parsed.warnings:
            result.warnings.extend(parsed.warnings)
        result.workouts.append(ParsedMessageWorkout(parsed=parsed, performed_on=chunk.date))
        return

    if chunk.kind == VOLLEYBALL:
        note = _clean_note(chunk.parts)
        result.workouts.append(
            ParsedMessageWorkout(
                parsed=_marker_workout(VOLLEYBALL, note),
                performed_on=chunk.date,
            )
        )
        return

    # gym / bodyweight
    exercise_text = _clean_exercise_text(chunk.parts)
    if not exercise_text:
        result.workouts.append(
            ParsedMessageWorkout(
                parsed=_marker_workout(chunk.kind, None),
                performed_on=chunk.date,
            )
        )
        return

    mode = BODYWEIGHT if chunk.kind == BODYWEIGHT else GYM
    try:
        parsed = parse_workout(exercise_text, mode=mode)
    except WorkoutParseError as exc:
        if _invalid_block_error(exc):
            result.errors.append(str(exc))
            return
        # Явно указан вид, но упражнения не распознаны — сохраняем отметку
        # с текстом в заметке, чтобы тренировка не потерялась.
        note = _clean_note(chunk.parts)
        result.workouts.append(
            ParsedMessageWorkout(
                parsed=_marker_workout(chunk.kind, note),
                performed_on=chunk.date,
            )
        )
        return

    parsed.kind = chunk.kind
    if parsed.warnings:
        result.warnings.extend(parsed.warnings)
    result.workouts.append(ParsedMessageWorkout(parsed=parsed, performed_on=chunk.date))


def parse_message(text: str, *, today: date | None = None) -> MessageParseResult:
    """Разбирает сообщение пользователя в одну или несколько тренировок.

    ``today`` — дата сообщения в часовом поясе пользователя (для «вчера»,
    «15 декабря» без года и т.п.).
    """

    result = MessageParseResult()
    raw = (text or "").strip()
    if not raw:
        return result

    resolved_today = today or date.today()
    kind_mentions = find_kind_mentions(raw)
    date_mentions, future_mentions = _collect_date_mentions(raw, today=resolved_today)
    for mention in future_mentions:
        label = raw[mention.start:mention.end]
        result.errors.append(
            f"Дата «{label}» в будущем ({mention.value.strftime('%d.%m.%Y')}) — "
            "тренировку можно записать только на сегодня или прошедшую дату."
        )
    chunks = _build_chunks(
        raw,
        kind_mentions,
        date_mentions,
        today=resolved_today,
        future_date_mentions=future_mentions,
    )
    for chunk in chunks:
        _process_chunk(chunk, result)
    return result
