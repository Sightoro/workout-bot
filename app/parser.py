"""Парсер текста тренировки.

На вход подаётся свободный текст (набранный вручную или расшифровка голосового
сообщения). На выходе — список упражнений, у каждого упражнения один или
несколько блоков «вес — подходы — повторения».

Поддерживаемые форматы (регистр, лишние пробелы, табы и пустые строки не важны):

    Жим лёжа 80x6                 -> 80 кг, 1 подход, 6 повторений
    Жим лёжа 80x6x3               -> 80 кг, 6 повторений, 3 подхода
    Жим лёжа 80 кг 3х6            -> 80 кг, 3 подхода, 6 повторений
    Жим лёжа 80x6 по 3            -> 80 кг, 3 подхода, 6 повторений
    Жим лёжа 80 на 1 на 6         -> 80 кг, 1 подход, 6 повторений
    Жим лёжа 90 на 2 по 3         -> 90 кг, 2 подхода, 3 повторения
    Жим лёжа 80 на 6              -> 80 кг, 1 подход, 6 повторений
    Жим лёжа 80 кг 3 подхода по 6 повторений
    Жим лёжа 3 подхода по 6 повторений с весом 80 кг
    Жим лёжа 80 3 6               -> 80 кг, 3 подхода, 6 повторений

Несколько блоков одного упражнения можно писать подряд (в одной строке или
на разных строках) — они попадут в одну запись упражнения. Новое упражнение
начинается там, где после блока снова появляется название.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

__all__ = [
    "ParsedSetGroup",
    "ParsedExercise",
    "ParsedWorkout",
    "WorkoutParseError",
    "normalize_text",
    "parse_workout",
]


class WorkoutParseError(ValueError):
    """Текст не удалось разобрать как тренировку."""


@dataclass(frozen=True)
class ParsedSetGroup:
    """Один блок подходов с одинаковым весом и числом повторений."""

    weight_kg: Decimal
    sets: int
    reps: int

    @property
    def volume_kg(self) -> Decimal:
        return self.weight_kg * self.sets * self.reps


@dataclass
class ParsedExercise:
    name: str
    groups: list[ParsedSetGroup] = field(default_factory=list)

    @property
    def total_sets(self) -> int:
        return sum(group.sets for group in self.groups)

    @property
    def total_reps(self) -> int:
        return sum(group.sets * group.reps for group in self.groups)

    @property
    def volume_kg(self) -> Decimal:
        return sum((group.volume_kg for group in self.groups), Decimal("0"))

    @property
    def max_weight_kg(self) -> Decimal:
        return max(group.weight_kg for group in self.groups)


@dataclass
class ParsedWorkout:
    exercises: list[ParsedExercise]
    normalized_text: str
    warnings: list[str] = field(default_factory=list)

    @property
    def total_volume_kg(self) -> Decimal:
        return sum((exercise.volume_kg for exercise in self.exercises), Decimal("0"))

    @property
    def total_sets(self) -> int:
        return sum(exercise.total_sets for exercise in self.exercises)


# ---------------------------------------------------------------------------
# Нормализация текста
# ---------------------------------------------------------------------------

_HORIZONTAL_SPACE_RE = re.compile(r"[^\S\n]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{2,}")

# Числительные, которые может выдать распознавание речи. Формы собраны так,
# чтобы не трогать слова вроде «трицепс» или «однако».
_NUMERAL_WORDS: dict[str, int] = {
    "ноль": 0,
    # 1
    "один": 1, "одна": 1, "одно": 1,
    # 2
    "два": 2, "две": 2,
    # 3-10 (только именительный падеж, чтобы не портить названия вроде
    # «жим одной рукой»)
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    # 11-19
    "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13,
    "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16,
    "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
    # десятки
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
    "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80,
    "девяносто": 90,
    # сотни
    "сто": 100, "двести": 200, "триста": 300, "четыреста": 400,
    "пятьсот": 500, "шестьсот": 600, "семьсот": 700, "восемьсот": 800,
    "девятьсот": 900,
}

_NUMERAL_SEQUENCE_RE = re.compile(
    r"(?<![\w])"
    + r"(?:"
    + "|".join(sorted((re.escape(word) for word in _NUMERAL_WORDS), key=len, reverse=True))
    + r")"
    + r"(?:\s+(?:"
    + "|".join(sorted((re.escape(word) for word in _NUMERAL_WORDS), key=len, reverse=True))
    + r"))*"
    + r"(?![\w])",
    re.IGNORECASE,
)


def _replace_numeral_sequence(match: re.Match[str]) -> str:
    words = re.split(r"\s+", match.group(0).lower())
    total = 0
    for word in words:
        value = _NUMERAL_WORDS.get(word)
        if value is None:  # pragma: no cover - защита от рассинхронизации словаря
            return match.group(0)
        total += value
    # Защита от бессмысленных сумм в названиях упражнений.
    if total > 999:
        return match.group(0)
    return str(total)


def _convert_numeral_words(text: str) -> str:
    # «ё» и «е» взаимозаменяемы в распознавании речи.
    previous = None
    result = text
    while previous != result:
        previous = result
        result = _NUMERAL_SEQUENCE_RE.sub(_replace_numeral_sequence, result)
    return result


def normalize_text(text: str) -> str:
    """Приводит текст к предсказуемому виду, не меняя смысл названий.

    * унифицирует переводы строк, неразрывные пробелы и табы;
    * убирает отступы и повторяющиеся пробелы внутри строк;
    * переводит числительные, записанные словами, в цифры;
    * убирает пустые строки.
    """

    if not isinstance(text, str):
        raise TypeError("text must be a string")

    text = (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\u00a0", " ")
        .replace("\u202f", " ")
        .replace("\u2009", " ")
        .replace("\u2007", " ")
        .replace("\t", " ")
        .replace("\f", " ")
        .replace("\v", " ")
    )
    # Типографские дефисы и минусы не должны склеивать слова.
    text = text.replace("−", "-").replace("–", "-").replace("—", "-")
    # Скобки вокруг блоков «(3 подхода по 6)» только мешают разбору.
    text = re.sub(r"[()\[\]{}]", " ", text)

    lines = []
    for raw_line in text.split("\n"):
        line = _HORIZONTAL_SPACE_RE.sub(" ", raw_line).strip()
        if line:
            lines.append(line)
    text = "\n".join(lines)
    text = _convert_numeral_words(text)
    text = _HORIZONTAL_SPACE_RE.sub(" ", text)
    text = _MULTI_NEWLINE_RE.sub("\n", text)
    return text.strip()


# ---------------------------------------------------------------------------
# Шаблоны блоков «вес — подходы — повторения»
# ---------------------------------------------------------------------------

_NUM = r"\d+(?:[.,]\d+)?"
_INT = r"\d+"

# Маркеры единиц измерения. Пробел перед ними необязателен: «80кг», «80 кг».
_KG_WORD = r"(?:кг|kg|килограмм(?:а|ов)?|кило)\.?(?![а-яёa-z])"
_SETS_WORD = r"(?:подход(?:а|ов|ы)?|подх\.?|сет(?:а|ов|ы)?|sets?)(?![а-яёa-z])"
_REPS_WORD = r"(?:повтор(?:ов|а|ы|ение|ения|ений|енья|еньев)?|повт\.?|раз(?:а)?|reps?)(?![а-яёa-z])"

_M_KG = rf"(?: ?{_KG_WORD})"
_M_KG_OPT = rf"(?: ?{_KG_WORD})?"
_M_SETS = rf"(?: ?{_SETS_WORD})"
_M_SETS_OPT = rf"(?: ?{_SETS_WORD})?"
_M_REPS = rf"(?: ?{_REPS_WORD})"
_M_REPS_OPT = rf"(?: ?{_REPS_WORD})?"

# Предлоги «на» / «по» перед числом. После предлога в нормализованном тексте
# всегда ровно один пробел.
_PREP = r"(?: ?(?:на|по) )"
_PREP_OPT = r"(?: ?(?:на|по) )?"
# Необязательный знак препинания (запятая, точка с запятой, двоеточие, тире,
# равно) и предлог перед следующим числом: «3 подхода, по 6 повторений»,
# «80 кг — 3 подхода по 6».
_PUNCT_OPT = r"(?: ?[,;:=-])?"
_LEAD_OPT = rf"{_PUNCT_OPT}{_PREP_OPT} ?"
# Разделитель «вес — следующий номер»: пробел, знак препинания или предлог.
_SEP = r"(?:(?: ?(?:на|по) )|(?: ?[,;:=-] ?)| )"
# Знак умножения / разделитель «x», «х», «*», «×», «·» (пробелы вокруг
# необязательны) и компактная косая черта «80/6/3» (только без пробелов,
# чтобы «80x6x3 / 90x4x3» можно было разделять косой чертой между блоками).
_X = r"(?: ?[xх*×·] ?|/)"
# Косая черта с пробелами поддерживается только для полной записи «80 / 6 / 3».
_X_SPACED_SLASH = r" ?/ ?"
# Ввод веса после подходов: «с весом 80», «с 80», «весом 80», «вес 80»,
# «на 80», «по 80» или просто «80». Перед вводом может стоять знак препинания.
_W_INTRO = rf"{_PUNCT_OPT}(?: ?(?:с|со) (?:весом |вес )?| ?(?:весом|вес) | ?(?:на|по) | )"

_START = r"(?<![\d.,])"
_END = r"(?![\w])"
_NO_MORE_X_NUM = r"(?! ?[xх*×·] ?\d)(?!/\d)"
_NO_SETS_AFTER = rf"(?! ?{_SETS_WORD})"


@dataclass(frozen=True)
class _SpecPattern:
    name: str
    regex: re.Pattern[str]
    priority: int


def _compile(name: str, template: str, priority: int = 0) -> _SpecPattern:
    return _SpecPattern(
        name=name,
        regex=re.compile(_START + template + _END, re.IGNORECASE),
        priority=priority,
    )


# Порядок в списке не критичен: совпадения выбираются по позиции, затем по
# длине, затем по priority. Более специфичные шаблоны получают больший priority.
_SPEC_PATTERNS: list[_SpecPattern] = [
    # --- Явные подписи «подходы» / «повторения» ----------------------------
    # 80 кг 3 подхода по 6 повторений
    _compile(
        "weight_sets_labeled_reps_labeled",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_LEAD_OPT}(?P<s>{_INT}){_M_SETS}{_LEAD_OPT}(?P<r>{_INT}){_M_REPS_OPT}",
        50,
    ),
    # 80 кг 3 подхода × 6 повторений
    _compile(
        "weight_sets_labeled_x_reps",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_LEAD_OPT}(?P<s>{_INT}){_M_SETS}{_X}(?P<r>{_INT}){_M_REPS_OPT}",
        50,
    ),
    # 80 кг 6 повторений 3 подхода
    _compile(
        "weight_reps_labeled_sets_labeled",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_LEAD_OPT}(?P<r>{_INT}){_M_REPS}{_LEAD_OPT}(?P<s>{_INT}){_M_SETS}",
        55,
    ),
    # 80 кг 6 повторений (один подход)
    _compile(
        "weight_reps_labeled_single",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_LEAD_OPT}(?P<r>{_INT}){_M_REPS}",
        40,
    ),
    # --- Предложная запись: «80 на 1 на 6», «90 на 2 по 3» -----------------
    _compile(
        "weight_prep_sets_prep_reps",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_PREP}(?P<s>{_INT}){_PREP}(?P<r>{_INT}){_M_REPS_OPT}",
        45,
    ),
    # 80 на 6 / 80 по 6 (один подход)
    _compile(
        "weight_prep_reps",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_PREP}(?P<r>{_INT}){_M_REPS_OPT}{_NO_SETS_AFTER}{_NO_MORE_X_NUM}",
        20,
    ),
    # 80 на 6, 3 подхода / 80 на 6 (3 подхода) -> 3 подхода по 6 повторений
    _compile(
        "weight_prep_reps_sets_labeled",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_PREP}(?P<r>{_INT}){_M_REPS_OPT}{_LEAD_OPT}(?P<s>{_INT}){_M_SETS}",
        47,
    ),
    # --- Компактная запись с x / * / × / · / / ----------------------------
    # 80x6x3 -> 80 кг, 6 повторений, 3 подхода (классическая запись)
    _compile(
        "weight_x_reps_x_sets",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_X}(?P<r>{_INT}){_X}(?P<s>{_INT}){_NO_MORE_X_NUM}",
        60,
    ),
    # 80 / 6 / 3 -> то же самое, но косая черта с пробелами
    _compile(
        "weight_spaced_slash_triple",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_X_SPACED_SLASH}(?P<r>{_INT}){_X_SPACED_SLASH}(?P<s>{_INT})(?!/ ?\d)",
        59,
    ),
    # 80 3x6 / 80 кг 3х6 / 80 на 3x6 / 80 кг 3 подхода x 6
    _compile(
        "weight_sets_x_reps",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_SEP}(?P<s>{_INT})(?:{_M_SETS} )?{_X}(?P<r>{_INT}){_M_REPS_OPT}{_NO_MORE_X_NUM}",
        48,
    ),
    # 80x6 по 3 / 80x6 на 3 подхода
    _compile(
        "weight_x_reps_prep_sets",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_X}(?P<r>{_INT}){_PREP}(?P<s>{_INT}){_M_SETS_OPT}",
        44,
    ),
    # 80x6 3 подхода / 80x6, 3 подхода / 80x6 (3 подхода)
    _compile(
        "weight_x_reps_sets_labeled",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_X}(?P<r>{_INT}){_LEAD_OPT}(?P<s>{_INT}){_M_SETS}",
        44,
    ),
    # 80x6 (один подход)
    _compile(
        "weight_x_reps",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_X}(?P<r>{_INT}){_M_REPS_OPT}{_NO_MORE_X_NUM}",
        10,
    ),
    # --- Числа без разделителей: «80 3 6» = вес подходы повторения --------
    _compile(
        "weight_sets_reps_spaces",
        rf"(?P<w>{_NUM}){_M_KG_OPT}{_SEP}(?P<s>{_INT}) (?P<r>{_INT})(?! ?[xх*×·] ?\d)(?!/\d)",
        5,
    ),
    # --- Запись «подходы ... повторения ... вес» ---------------------------
    # 3 подхода по 6 повторений с весом 80 кг
    _compile(
        "sets_labeled_reps_weight_last",
        rf"(?P<s>{_INT}){_M_SETS}{_LEAD_OPT}(?P<r>{_INT}){_M_REPS_OPT}{_W_INTRO}(?P<w>{_NUM}){_M_KG_OPT}",
        46,
    ),
    # 6 повторений 3 подхода 80 кг
    _compile(
        "reps_labeled_sets_weight_last",
        rf"(?P<r>{_INT}){_M_REPS}{_LEAD_OPT}(?P<s>{_INT}){_M_SETS}{_W_INTRO}(?P<w>{_NUM}){_M_KG_OPT}",
        46,
    ),
    # 6 повторений 80 кг (один подход)
    _compile(
        "reps_labeled_weight_last_single",
        rf"(?P<r>{_INT}){_M_REPS}{_W_INTRO}(?P<w>{_NUM}){_M_KG_OPT}",
        32,
    ),
    # 3x6 с весом 80 кг / 3 подхода x 6 80 кг
    _compile(
        "sets_x_reps_weight_last",
        rf"(?P<s>{_INT})(?:{_M_SETS} )?{_X}(?P<r>{_INT}){_M_REPS_OPT}{_W_INTRO}(?P<w>{_NUM}){_M_KG_OPT}",
        30,
    ),
]


# ---------------------------------------------------------------------------
# Разбор совпадений и склейка упражнений
# ---------------------------------------------------------------------------

_CONNECTORS = {
    "и", "а", "затем", "потом", "далее", "после", "этого", "еще", "ещё",
    "также", "плюс", "сделал", "сделала", "выполнил", "выполнила", "было",
    "упражнение", "дальше", "следом", "все", "всё", "готово",
    # служебные слова, которые могут остаться от нестандартной записи блока
    "на", "по", "с", "со", "вес", "весом", "кг", "kg", "подход", "подхода",
    "подходов", "подходы", "подх", "сет", "сета", "сетов", "повтор", "повтора",
    "повторов", "повторы", "повторение", "повторения", "повторений", "повт",
    "раз", "раза", "сетов", "сет",
}

_LEADING_FILLERS = [
    "сегодня", "тренировка", "тренировки", "тренировку", "зал", "в зале",
    "сделал", "сделала", "выполнил", "выполнила", "ну", "вот", "так",
    "в общем", "короче", "начал", "начала", "первое", "первым", "я", "мы",
]

_NAME_STRIP_CHARS = " \t\n-—–:;,.!?()[]{}\"'«»„“”•·*+…"
_NAME_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+(?:[-/][A-Za-zА-Яа-яЁё0-9]+)*")


@dataclass
class _MatchedSpec:
    start: int
    end: int
    weight: Decimal
    sets: int
    reps: int
    raw: str


@dataclass
class _Candidate:
    start: int
    end: int
    priority: int
    raw: str
    valid: bool
    weight: Decimal | None = None
    sets: int = 0
    reps: int = 0
    is_blocker: bool = False


# Цепочка из трёх и более чисел через x: «80x6x3x2». Нужна, чтобы обрывки
# такой цепочки не разбирались как самостоятельные блоки.
_X_CHAIN_RE = re.compile(
    r"(?<![\d.,])\d+(?:[.,]\d+)?(?:" + _M_KG_OPT + _X + r"\d+){2,}",
    re.IGNORECASE,
)


def _to_decimal(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.replace(",", "."))
        if not value.is_finite() or value <= 0 or value > Decimal("2000"):
            return None
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, ArithmeticError):
        return None


def _make_candidate(pattern: _SpecPattern, match: re.Match[str]) -> _Candidate:
    raw = match.group(0)
    weight = _to_decimal(match.group("w"))
    sets = int(match.group("s")) if "s" in pattern.regex.groupindex else 1
    reps = int(match.group("r"))
    # Разумные границы защищают от опечаток и случайных чисел в тексте.
    valid = (
        weight is not None
        and 1 <= sets <= 100
        and 1 <= reps <= 1000
        and weight <= Decimal("2000")
    )
    return _Candidate(
        start=match.start(),
        end=match.end(),
        priority=pattern.priority,
        raw=raw.strip(),
        valid=valid,
        weight=weight,
        sets=sets,
        reps=reps,
    )


def _find_specs(text: str) -> tuple[list[_MatchedSpec], list[str]]:
    candidates: list[_Candidate] = []

    for pattern in _SPEC_PATTERNS:
        for match in pattern.regex.finditer(text):
            candidates.append(_make_candidate(pattern, match))

    # Цепочки через x с лишними числами считаем «занятыми»: корректный блок
    # ровно с таким же span (например, 80x6x3) выигрывает за счёт приоритета.
    for match in _X_CHAIN_RE.finditer(text):
        candidates.append(
            _Candidate(
                start=match.start(),
                end=match.end(),
                priority=-1,
                raw=match.group(0).strip(),
                valid=False,
                is_blocker=True,
            )
        )

    # Сначала более ранние совпадения; при одинаковом начале — более длинные
    # (и затем более приоритетные). Вложенные совпадения отбрасываются, поэтому
    # «80x6» внутри «80x6x3» или «6x101» внутри некорректного «80x6x101» не
    # превращаются в отдельные подходы.
    candidates.sort(key=lambda c: (c.start, -(c.end - c.start), -c.priority))

    selected: list[_MatchedSpec] = []
    warnings: list[str] = []
    seen_warnings: set[str] = set()
    last_end = -1

    for candidate in candidates:
        if candidate.start < last_end:
            continue
        last_end = candidate.end
        if candidate.valid and candidate.weight is not None:
            selected.append(
                _MatchedSpec(
                    start=candidate.start,
                    end=candidate.end,
                    weight=candidate.weight,
                    sets=candidate.sets,
                    reps=candidate.reps,
                    raw=candidate.raw,
                )
            )
        elif not candidate.is_blocker:
            warning = f"Пропущен некорректный блок: «{candidate.raw}»"
            if warning not in seen_warnings:
                warnings.append(warning)
                seen_warnings.add(warning)

    return selected, warnings


def _tokens(text: str) -> list[str]:
    return _NAME_TOKEN_RE.findall(text.lower().replace("ё", "е"))


def _is_connector_only(fragment: str) -> bool:
    """True, если между двумя блоками нет ничего, кроме связок и знаков."""

    tokens = _tokens(fragment)
    for token in tokens:
        if token in _CONNECTORS:
            continue
        # Числа и «обрывки» единиц измерения (например, «3 подхода») считаем
        # продолжением предыдущего блока, а не названием упражнения.
        if token.isdigit():
            continue
        return False
    return True


def _clean_name(fragment: str) -> str:
    """Вытаскивает название упражнения из куска текста."""

    fragment = fragment.strip()
    if not fragment:
        return ""

    tokens = _NAME_TOKEN_RE.findall(fragment)
    # Убираем ведущие связки и заполнители: «и затем приседания» -> «приседания».
    index = 0
    changed = True
    while index < len(tokens) and changed:
        changed = False
        token = tokens[index].lower().replace("ё", "е")
        if token in _CONNECTORS or token.isdigit():
            index += 1
            changed = True
            continue
        for filler in _LEADING_FILLERS:
            filler_parts = filler.split()
            window = [t.lower().replace("ё", "е") for t in tokens[index:index + len(filler_parts)]]
            if window == filler_parts:
                index += len(filler_parts)
                changed = True
                break

    tokens = tokens[index:]
    if not tokens:
        return ""
    name = " ".join(tokens)
    name = name.strip(_NAME_STRIP_CHARS)
    name = re.sub(r"\s+", " ", name)
    if not name:
        return ""
    # Первая буква заглавная — так аккуратнее в интерфейсе и ответах бота.
    return name[0].upper() + name[1:]


def _name_key(name: str) -> str:
    return name.lower().replace("ё", "е").strip()


def parse_workout(text: str) -> ParsedWorkout:
    """Разбирает текст тренировки.

    Raises:
        WorkoutParseError: если текст пустой, в нём нет названия упражнения
            или не найдено ни одного корректного блока «вес-подходы-повторы».
    """

    normalized = normalize_text(text or "")
    if not normalized:
        raise WorkoutParseError("Сообщение пустое. Пришлите текст тренировки.")

    specs, warnings = _find_specs(normalized)
    if not specs:
        if warnings:
            raise WorkoutParseError(
                f"Не удалось найти корректные подходы с весом и повторениями. {warnings[0]}. "
                "Проверьте вес (до 2000 кг), число подходов (1–100) и повторений (1–1000)."
            )
        raise WorkoutParseError(
            "Не удалось найти подходы с весом и повторениями. "
            "Например: «Жим лёжа 80 на 3 по 8» или «Приседания 100x5x5»."
        )

    first_spec = specs[0]
    first_name = _clean_name(normalized[: first_spec.start])
    if not first_name:
        raise WorkoutParseError(
            f"Перед блоками не указано название упражнения (первый блок: «{first_spec.raw.strip()}»). "
            "Например: «Жим лёжа 80x6x3»."
        )

    exercises: list[ParsedExercise] = []
    index_by_key: dict[str, int] = {}

    def add_group(name: str, spec: _MatchedSpec) -> None:
        key = _name_key(name)
        group = ParsedSetGroup(weight_kg=spec.weight, sets=spec.sets, reps=spec.reps)
        if key in index_by_key:
            exercises[index_by_key[key]].groups.append(group)
        else:
            index_by_key[key] = len(exercises)
            exercises.append(ParsedExercise(name=name, groups=[group]))

    current_name = first_name
    add_group(current_name, first_spec)

    for previous, spec in zip(specs, specs[1:]):
        gap = normalized[previous.end:spec.start]
        if _is_connector_only(gap):
            add_group(current_name, spec)
            continue
        new_name = _clean_name(gap)
        if not new_name:
            add_group(current_name, spec)
            continue
        current_name = new_name
        add_group(current_name, spec)

    trailing = normalized[specs[-1].end:]
    if not _is_connector_only(trailing) and _clean_name(trailing):
        warnings.append(f"Текст после последнего упражнения не распознан: «{_clean_name(trailing)}»")

    return ParsedWorkout(
        exercises=exercises,
        normalized_text=normalized,
        warnings=warnings,
    )
