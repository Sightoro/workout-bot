"""Виды тренировок: метаданные, ключевые слова и распознавание упоминаний.

Поддерживаются три вида:

* ``gym`` — зал / силовая тренировка (по умолчанию для обычных записей с весом);
* ``volleyball`` — волейбол (можно просто отметить, без упражнений);
* ``bodyweight`` — тренировка с собственным весом (воркаут, без железа).

Модуль не зависит от парсера упражнений, чтобы его можно было использовать
и в API/форматировании, и в разборе свободного текста сообщения.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

GYM = "gym"
VOLLEYBALL = "volleyball"
BODYWEIGHT = "bodyweight"

DEFAULT_KIND = GYM
KIND_ORDER: tuple[str, ...] = (GYM, VOLLEYBALL, BODYWEIGHT)


@dataclass(frozen=True)
class WorkoutKindInfo:
    code: str
    # Короткое название для интерфейса и кнопок: «Зал», «Волейбол», «Свой вес».
    label: str
    # Полное название для журнала и ответов бота.
    title: str
    symbol: str
    color: str
    aliases: tuple[str, ...]


WORKOUT_KINDS: dict[str, WorkoutKindInfo] = {
    GYM: WorkoutKindInfo(
        code=GYM,
        label="Зал",
        title="Зал",
        symbol="🏋️",
        color="#c9f158",
        aliases=(
            "зал",
            "в зал",
            "в зале",
            "из зала",
            "зале",
            "зала",
            "залу",
            "залом",
            "залы",
            "залов",
            "залл",
            "залле",
            "тренажерный зал",
            "тренажерного зала",
            "тренажерном зале",
            "в тренажерном зале",
            "в тренажерный зал",
            "тренажерка",
            "тренажерку",
            "тренажерке",
            "тренажерки",
            "качалка",
            "в качалке",
            "в качалку",
            "качалку",
            "качалке",
            "качалки",
            "gym",
            "силовая",
            "силовая тренировка",
            "силовую тренировку",
            "силовой",
        ),
    ),
    VOLLEYBALL: WorkoutKindInfo(
        code=VOLLEYBALL,
        label="Волейбол",
        title="Волейбол",
        symbol="🏐",
        color="#ffb26b",
        aliases=(
            "волейбол",
            "в волейбол",
            "волейбола",
            "волейболу",
            "волейболом",
            "волейболе",
            "волейболл",
            "волейк",
            "волейка",
            "волейке",
            "пляжный волейбол",
            "пляжного волейбола",
            "пляжном волейболе",
            "пляжка",
            "пляжку",
            "volleyball",
            "voleyball",
            "volley",
        ),
    ),
    BODYWEIGHT: WorkoutKindInfo(
        code=BODYWEIGHT,
        label="Свой вес",
        title="С собственным весом",
        symbol="🤸",
        color="#8fd3ff",
        aliases=(
            "с собственным весом",
            "собственным весом",
            "собственный вес",
            "собственного веса",
            "своим весом",
            "свой вес",
            "своего веса",
            "своем весе",
            "вес тела",
            "весом тела",
            "с весом тела",
            "веса тела",
            "без веса",
            "без железа",
            "без инвентаря",
            "без снарядов",
            "воркаут",
            "воркаута",
            "воркауте",
            "воркаутом",
            "воркауты",
            "воркаутик",
            "street workout",
            "streetworkout",
            "bodyweight",
            "body weight",
            "бодивес",
            "бодивейт",
            "физуха",
            "физуху",
            "физухой",
            "офп",
            "общефизическая подготовка",
            "функционалка",
            "функционалку",
            "функциональная тренировка",
            "функциональную тренировку",
            "круговая",
            "круговую",
            "круговая тренировка",
            "круговую тренировку",
        ),
    ),
}


def get_kind_info(kind: str | None) -> WorkoutKindInfo:
    """Метаданные вида; неизвестное значение безопасно считается залом."""

    return WORKOUT_KINDS.get((kind or "").strip().lower(), WORKOUT_KINDS[GYM])


def kind_label(kind: str | None) -> str:
    return get_kind_info(kind).label


def normalize_for_matching(text: str) -> str:
    """Нижний регистр и ``ё → е`` без изменения длины строки (важно для позиций)."""

    return text.lower().replace("ё", "е")


_WORD_CHAR = r"[a-zа-я0-9]"

# Точные шаблоны для каждого вида. Сюда попадают регулярные выражения для
# словоформ, которые неудобно перечислять списком.
_EXTRA_PATTERNS: dict[str, tuple[str, ...]] = {
    VOLLEYBALL: (
        r"в[оа]лейбол[а-я]{0,4}",
        r"volley\w{0,4}",
    ),
    BODYWEIGHT: (
        # Опечатки в «собственным весом»: «собствинным весом», «собственым весом».
        r"(?:с\s+)?собств[а-я]{1,10}\s+вес[а-я]{0,3}",
        r"(?:с\s+)?сво[а-я]{1,4}\s+вес[а-я]{0,3}",
    ),
}

# Нечёткие «опорные» слова для опечаток: (слово, минимальный порог, минимальная длина токена).
_FUZZY_BASES: dict[str, tuple[tuple[str, float, int], ...]] = {
    GYM: (
        ("зал", 85.0, 3),
        ("тренажерка", 85.0, 7),
        ("качалка", 85.0, 6),
    ),
    VOLLEYBALL: (
        ("волейбол", 85.0, 6),
    ),
    BODYWEIGHT: (
        ("воркаут", 85.0, 6),
        ("bodyweight", 86.0, 8),
        ("бодивес", 85.0, 6),
        ("физуха", 84.0, 5),
        ("функционалка", 85.0, 8),
        ("круговая", 86.0, 7),
    ),
}

_TOKEN_RE = re.compile(r"[a-zа-я0-9]+")


def _build_exact_patterns() -> dict[str, list[re.Pattern[str]]]:
    result: dict[str, list[re.Pattern[str]]] = {}
    for kind, info in WORKOUT_KINDS.items():
        patterns: list[re.Pattern[str]] = []
        # Длинные фразы первыми — регулярка всё равно ищет все вхождения,
        # но порядок помогает при равных позициях.
        for alias in sorted(info.aliases, key=len, reverse=True):
            words = alias.split()
            body = r"[\s-]+".join(re.escape(word) for word in words)
            patterns.append(
                re.compile(rf"(?<!{_WORD_CHAR}){body}(?!{_WORD_CHAR})")
            )
        for extra in _EXTRA_PATTERNS.get(kind, ()):
            patterns.append(re.compile(rf"(?<!{_WORD_CHAR})(?:{extra})(?!{_WORD_CHAR})"))
        result[kind] = patterns
    return result


_EXACT_PATTERNS = _build_exact_patterns()


@dataclass(frozen=True)
class KindMention:
    kind: str
    start: int
    end: int
    text: str


def _overlaps(span: tuple[int, int], spans: list[tuple[int, int]]) -> bool:
    start, end = span
    return any(start < other_end and other_start < end for other_start, other_end in spans)


def find_kind_mentions(text: str) -> list[KindMention]:
    """Находит в тексте упоминания видов тренировок (без пересечений).

    Позиции относятся к исходной строке ``text``. Регистр и ``ё/е`` не важны,
    опечатки вроде «валейбол» или «залл» распознаются нечётким слоем.
    """

    if not text:
        return []
    normalized = normalize_for_matching(text)
    candidates: list[tuple[int, int, int, str]] = []  # start, end, priority, kind

    for kind, patterns in _EXACT_PATTERNS.items():
        for pattern in patterns:
            for match in pattern.finditer(normalized):
                candidates.append((match.start(), match.end(), 2, kind))

    tokens = [(m.group(0), m.start(), m.end()) for m in _TOKEN_RE.finditer(normalized)]
    for token, tok_start, tok_end in tokens:
        best: tuple[float, str] | None = None
        for kind, bases in _FUZZY_BASES.items():
            for base, threshold, min_len in bases:
                if len(token) < min_len:
                    continue
                # Дешёвая отсечка: первая буква обычно не страдает от опечаток,
                # но для коротких слов полагаемся только на полный RapidFuzz.
                score = float(fuzz.ratio(token, base))
                if score >= threshold and (best is None or score > best[0]):
                    best = (score, kind)
        if best is not None:
            candidates.append((tok_start, tok_end, 1, best[1]))

    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0]), -item[2]))
    selected: list[tuple[int, int]] = []
    mentions: list[KindMention] = []
    for start, end, _priority, kind in candidates:
        if _overlaps((start, end), selected):
            continue
        selected.append((start, end))
        mentions.append(KindMention(kind=kind, start=start, end=end, text=text[start:end]))
    mentions.sort(key=lambda item: item.start)
    return mentions


# ---------------------------------------------------------------------------
# Распознавание упражнений с собственным весом
# ---------------------------------------------------------------------------

# Слова-маркеры упражнений, которые обычно делают с собственным весом.
_BODYWEIGHT_STEMS: tuple[str, ...] = (
    "отжиман",
    "подтягиван",
    "планк",
    "берпи",
    "бурпи",
    "скручиван",
    "выпад",
    "выпрыгиван",
    "запрыгиван",
    "пистолет",
    "скакалк",
    "джампинг",
    "зашагиван",
    "лодочк",
    "уголок",
    "велосипед",
    "ножниц",
    "альпинист",
    "заминк",
)

_BODYWEIGHT_PHRASES: tuple[str, ...] = (
    "подъем ног",
    "подъем колен",
    "подъем туловища",
    "подъемы туловища",
    "подъем корпуса",
    "ягодичный мост",
    "ягодичный мостик",
    "воздушные приседания",
    "приседания без веса",
    "приседания с собственным весом",
    "пресс",
)

# Если в названии есть один из этих признаков, упражнение считается силовым
# (со штангой/гантелями/весом), даже если в нём встречается «брусья» или «мост».
_WEIGHTED_TOKEN_PREFIXES: tuple[str, ...] = (
    "жим",
    "тяг",
    "штан",
    "гантел",
    "гир",
    "блок",
    "тренажер",
    "штанг",
)

_WEIGHTED_PHRASES: tuple[str, ...] = (
    "с весом",
    "с гантел",
    "со штанг",
    "с штанг",
    "с блином",
    "с гирей",
)

_EQUIPMENT_ONLY_RE = re.compile(
    r"^(?:(?:на|в|со|с)\s+)?(?:турник\w*|перекладин\w*|брусь\w*|брусьях|полу|пол)$"
)


def is_bodyweight_exercise(name: str) -> bool:
    """Похоже ли название упражнения на упражнение с собственным весом.

    Нужно только для неоднозначной записи из двух чисел без «кг»:
    «Отжимания 3x15» — это 3 подхода по 15, а не 3 кг на 15 повторений.
    """

    normalized = normalize_for_matching(name or "")
    normalized = re.sub(r"[^a-zа-я0-9\s-]", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if not normalized:
        return False

    tokens = normalized.split()
    # «Подтягивания с весом» — уже не чистый собственный вес. Проверяем
    # начало слов, чтобы «отжимания» не считались «жимом».
    if any(token.startswith(prefix) for token in tokens for prefix in _WEIGHTED_TOKEN_PREFIXES):
        return False
    if any(phrase in f" {normalized} " for phrase in _WEIGHTED_PHRASES):
        return False

    if any(phrase in normalized for phrase in _BODYWEIGHT_PHRASES):
        return True
    if any(stem in normalized for stem in _BODYWEIGHT_STEMS):
        return True
    # Отдельные снаряды без уточнения («турник», «брусья», «на перекладине»).
    if len(tokens) <= 3 and _EQUIPMENT_ONLY_RE.match(normalized):
        return True
    return False


_SOFT_BODYWEIGHT_STEMS: tuple[str, ...] = (
    "приседан",
    "выпад",
    "зашагиван",
    "ягодичный мост",
    "мостик",
)


def is_soft_bodyweight_exercise(name: str) -> bool:
    """Упражнение, которое часто делают без веса, но и с весом тоже.

    Нужно для записей вроде «Приседания 3x20» (3 подхода по 20) без «кг»:
    если числа маленькие и нет явного веса, считаем это собственным весом.
    «Приседания 80x6» при этом остаются штангой 80 кг.
    """

    normalized = normalize_for_matching(name or "")
    tokens = re.findall(r"[a-zа-я0-9]+", normalized)
    if not tokens:
        return False
    if any(token.startswith(prefix) for token in tokens for prefix in _WEIGHTED_TOKEN_PREFIXES):
        return False
    if any(phrase in f" {normalized} " for phrase in _WEIGHTED_PHRASES):
        return False
    return any(stem in normalized for stem in _SOFT_BODYWEIGHT_STEMS)


__all__ = [
    "BODYWEIGHT",
    "DEFAULT_KIND",
    "GYM",
    "KIND_ORDER",
    "VOLLEYBALL",
    "WORKOUT_KINDS",
    "KindMention",
    "WorkoutKindInfo",
    "find_kind_mentions",
    "get_kind_info",
    "is_bodyweight_exercise",
    "is_soft_bodyweight_exercise",
    "kind_label",
    "normalize_for_matching",
]
