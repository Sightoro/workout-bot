"""Канонизация названий упражнений (entity resolution для дневника тренировок).

Задача модуля — по названию, которое пришло из текста или расшифровки
голосового (с опечатками, другой формулировкой, порядком слов), определить,
к какому уже существующему упражнению пользователя оно относится, или создать
новое. Это нужно, чтобы «Жим лёжа», «жим лежа», «жим штанги лежа» и «жым лежа»
попадали в одну строку журнала, а «румынская тяга» и «становая тяга» — нет.

Алгоритм гибридный и полностью локальный (без внешних API и ML-моделей):

1. Нормализация: регистр, ё→е, пунктуация, латинские двойники букв, стоп-слова,
   лёгкая морфологическая основа русских слов и фонетический ключ (для ошибок
   распознавания речи).
2. Точные слои:
   - точное совпадение нормализованного названия/алиаса;
   - совпадение с точностью до порядка слов;
   - совпадение по основе слов (падежи/окончания: «становой тяги» = «становая тяга»).
   Сначала проверяются алиасы и канонические упражнения пользователя, затем
   встроенный справочник популярных упражнений.
3. Нечёткий слой (RapidFuzz + собственные признаки):
   - сходство строк (Indel);
   - сходство токенов без учёта порядка слов;
   - фонетическое сходство (оглушение согласных, редукция гласных, ы/и, е/и);
   - сходство морфологических основ.
   Итоговая оценка — взвешенная сумма. Порог `AUTO_MATCH_THRESHOLD` подобран
   так, чтобы исправлять 1–2 ошибки распознавания в слове, но не склеивать
   разные упражнения.
4. Контекстные ограничители (guardrails): смысловые классы-признаки
   (действие, положение, направление, хват, мышечная группа, тип становой,
   наклон, снаряд). Если у запроса и кандидата есть конфликтующие значения
   одного класса («верхнего» vs «нижнего», «лёжа» vs «стоя», «сгибания» vs
   «разгибания», «штанги» vs «гантели»), кандидат исключается даже при высокой
   строковой похожести.
5. Память пользователя: успешные совпадения сохраняются как алиасы в БД
   (`exercise_aliases`), поэтому дальше даже нестандартное название или
   опечатка находятся точным слоем. Неуверенные совпадения не применяются:
   создаётся новое упражнение, чтобы не испортить историю.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from rapidfuzz import distance, fuzz

from app.exercise_catalog import EXERCISE_CATALOG, CatalogEntry

__all__ = [
    "AUTO_MATCH_THRESHOLD",
    "AMBIGUITY_MARGIN",
    "ExistingExercise",
    "ExerciseResolution",
    "ExerciseNameResolver",
    "clean_display_name",
    "normalize_exercise_key",
    "resolve_exercise_name",
]

AUTO_MATCH_THRESHOLD = 0.85
AMBIGUITY_MARGIN = 0.03

_STOP_WORDS = frozenset(
    {
        "в", "на", "с", "со", "и", "для", "по", "к", "о", "об", "от", "до",
        "под", "над", "при", "за", "из", "без", "ли", "же", "the", "with",
        "of", "a", "an", "and", "on", "in", "for", "to",
    }
)

_LATIN_LOOKALIKES = str.maketrans(
    {
        "a": "а",
        "c": "с",
        "e": "е",
        "h": "н",
        "k": "к",
        "m": "м",
        "o": "о",
        "p": "р",
        "t": "т",
        "x": "х",
        "y": "у",
    }
)

_CYRILLIC_RE = re.compile(r"[а-я]")
_NON_WORD_RE = re.compile(r"[^a-zа-я0-9]+")

# Окончания для очень лёгкого стемминга. Стрижём только если основа остаётся
# не короче 3 символов; этого достаточно для падежей и кратких форм, но мало
# для опасных склеек разных слов.
_RU_ENDINGS = tuple(
    sorted(
        {
            "иями", "ями", "ами", "ией", "иях", "иям", "ием", "ого", "его",
            "ому", "ему", "ыми", "ими", "ою", "ею", "ых", "их", "ая", "яя",
            "ое", "ее", "ые", "ие", "ый", "ий", "ой", "ей", "ую", "юю",
            "ия", "ие", "ию", "ья", "ье", "ьи", "ов", "ев", "им", "ым",
            "ом", "ем", "ам", "ям", "ах", "ях", "а", "я", "о", "е", "ы",
            "и", "у", "ю", "ь", "й",
        },
        key=len,
        reverse=True,
    )
)

_VOICING = str.maketrans({"б": "п", "в": "ф", "г": "к", "д": "т", "ж": "ш", "з": "с"})
_VOWEL_REDUCTION = str.maketrans(
    {"о": "а", "я": "а", "е": "и", "ё": "и", "э": "и", "ы": "и", "ю": "у"}
)
_SOFT_SIGNS = str.maketrans({"ь": "", "ъ": "", "й": ""})

# Смысловые классы для guardrails. Значение считается присутствующим, если
# сработал хотя бы один regex из его списка.
_TAG_RULES: dict[str, tuple[tuple[str, tuple[re.Pattern[str], ...]], ...]] = {}


def _rules(class_name: str, values: Mapping[str, tuple[str, ...]]) -> None:
    _TAG_RULES[class_name] = tuple(
        (value, tuple(re.compile(pattern) for pattern in patterns))
        for value, patterns in values.items()
    )


_rules(
    "action",
    {
        "жим": (r"\bжим",),
        "тяга": (r"\bтяг",),
        "присед": (r"\bприсед", r"\bприседа"),
        "выпад": (r"\bвыпад",),
        "подъем": (r"\bподъем",),
        "сгибание": (r"\bсгибан",),
        "разгибание": (r"\bразгибан",),
        "разводка": (r"\bразводк", r"\bразведен"),
        "сведение": (r"\bсведен",),
        "махи": (r"\bмах",),
        "шраги": (r"\bшраг",),
        "скручивание": (r"\bскручиван", r"\bкранч"),
        "подтягивание": (r"\bподтягиван",),
        "отжимание": (r"\bотжиман",),
        "планка": (r"\bпланк",),
        "гиперэкстензия": (r"\bгиперэкстенз",),
        "пуловер": (r"\bпуловер",),
        "мост": (r"\bмост",),
    },
)
_rules(
    "position",
    {
        "лежа": (r"\bлеж",),
        "стоя": (r"\bстоя",),
        "сидя": (r"\bсидя",),
    },
)
_rules(
    "direction",
    {
        "верх": (r"\bверхн", r"\bсверху"),
        "низ": (r"\bнижн", r"\bснизу"),
    },
)
_rules(
    "grip",
    {
        "узкий": (r"\bузк",),
        "широкий": (r"\bширок",),
        "обратный": (r"\bобратн",),
        "нейтральный": (r"\bнейтральн",),
    },
)
_rules(
    "muscle",
    {
        "бицепс": (r"\bбицепс",),
        "трицепс": (r"\bтрицепс",),
        "плечи": (r"\bплеч", r"\bдельт"),
        "грудь": (r"\bгруд",),
        "спина": (r"\bспин",),
        "ноги": (r"\bног",),
        "ягодицы": (r"\bягодиц", r"\bтазобедр"),
        "пресс": (r"\bпресс",),
        "икры": (r"\bикр",),
        "предплечья": (r"\bпредплеч",),
        "трапеция": (r"\bтрапец",),
    },
)
_rules(
    "deadlift",
    {
        "румынская": (r"\bрумын",),
        "становая": (r"\bстанов",),
        "сумо": (r"\bсуммо",),
    },
)
_rules(
    "incline",
    {
        "наклонная": (r"\bнаклонн",),
        "внаклоне": (r"\bнаклоне\b",),
        "горизонтальная": (r"\bгоризонт",),
    },
)
_rules(
    "equipment",
    {
        "штанга": (r"\bштанг",),
        "гантель": (r"\bгантел",),
        "блок": (r"\bблок",),
        "тренажер": (r"\bтренажер",),
        "гиря": (r"\bгир",),
        "кроссовер": (r"\bкроссовер",),
        "смит": (r"\bсмит",),
    },
)


@dataclass(frozen=True)
class ExistingExercise:
    """Каноническое упражнение, уже сохранённое у пользователя."""

    id: int
    name: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExerciseResolution:
    canonical_name: str
    confidence: float
    method: str
    matched_existing_id: int | None = None
    matched_form: str | None = None
    is_new: bool = False
    ambiguous: bool = False
    alternatives: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class _PreparedForm:
    target_key: str
    canonical_name: str
    existing_id: int | None
    source: str
    form: str
    norm: str
    sorted_tokens: tuple[str, ...]
    sorted_norm: str
    stem_key: tuple[str, ...]
    stem_norm: str
    phon_norm: str
    tags: dict[str, frozenset[str]] = field(compare=False, hash=False)


def clean_display_name(raw_name: str) -> str:
    """Аккуратное отображаемое имя без изменения смысла."""

    if not isinstance(raw_name, str):
        raise TypeError("Название упражнения должно быть строкой")
    text = raw_name.replace("\u00a0", " ").replace("\t", " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = text.strip(" .,;:-—–()[]{}\"'«»„“”•·*+…")
    if not text:
        return ""
    return text[0].upper() + text[1:]


def _tokenize(raw_name: str) -> tuple[str, ...]:
    text = raw_name.lower().replace("ё", "е")
    text = _NON_WORD_RE.sub(" ", text).strip()
    tokens: list[str] = []
    for token in text.split():
        if _CYRILLIC_RE.search(token):
            # Распознавание иногда подставляет латинские двойники букв:
            # «жим лeжа» с латинской e. Чиним только токены с кириллицей.
            token = token.translate(_LATIN_LOOKALIKES)
        if token in _STOP_WORDS:
            continue
        tokens.append(token)
    return tuple(tokens)


def normalize_exercise_key(raw_name: str) -> str:
    """Ключ для точного сравнения и хранения алиасов."""

    return " ".join(_tokenize(raw_name or ""))


def _stem_token(token: str) -> str:
    if not _CYRILLIC_RE.search(token):
        # Простейшая обработка английских множественных чисел.
        if token.isascii() and token.isalpha() and len(token) > 3:
            if token.endswith("ies"):
                return token[:-3] + "y"
            if token.endswith("es") and token.endswith(("ses", "xes", "zes", "ches", "shes")):
                return token[:-2]
            if token.endswith("s") and not token.endswith("ss"):
                return token[:-1]
        return token

    for ending in _RU_ENDINGS:
        if len(token) - len(ending) >= 3 and token.endswith(ending):
            return token[: -len(ending)]
    return token


def _phonetic_word(token: str) -> str:
    if not _CYRILLIC_RE.search(token):
        return token
    word = token.replace("ё", "е").translate(_SOFT_SIGNS)
    word = word.translate(_VOICING).translate(_VOWEL_REDUCTION)
    result: list[str] = []
    for char in word:
        if not result or result[-1] != char:
            result.append(char)
    return "".join(result)


def _extract_tags(norm: str) -> dict[str, frozenset[str]]:
    tags: dict[str, frozenset[str]] = {}
    for class_name, rules in _TAG_RULES.items():
        found = {
            value
            for value, patterns in rules
            if any(pattern.search(norm) for pattern in patterns)
        }
        if found:
            tags[class_name] = frozenset(found)
    return tags


def _prepare(
    raw_form: str,
    *,
    target_key: str,
    canonical_name: str,
    existing_id: int | None,
    source: str,
) -> _PreparedForm:
    tokens = _tokenize(raw_form)
    sorted_tokens = tuple(sorted(tokens))
    stems = tuple(sorted(_stem_token(token) for token in tokens))
    phon = tuple(sorted(_phonetic_word(token) for token in tokens))
    norm = " ".join(tokens)
    sorted_norm = " ".join(sorted_tokens)
    stem_norm = " ".join(stems)
    phon_norm = " ".join(phon)
    return _PreparedForm(
        target_key=target_key,
        canonical_name=canonical_name,
        existing_id=existing_id,
        source=source,
        form=raw_form,
        norm=norm,
        sorted_tokens=sorted_tokens,
        sorted_norm=sorted_norm,
        stem_key=stems,
        stem_norm=stem_norm,
        phon_norm=phon_norm,
        tags=_extract_tags(sorted_norm),
    )


def _tags_conflict(query_tags: Mapping[str, frozenset[str]], candidate_tags: Mapping[str, frozenset[str]]) -> bool:
    for class_name, query_values in query_tags.items():
        candidate_values = candidate_tags.get(class_name)
        if candidate_values and query_values.isdisjoint(candidate_values):
            return True
    return False


def _similarity(query: _PreparedForm, candidate: _PreparedForm) -> float:
    raw = distance.Indel.normalized_similarity(query.sorted_norm, candidate.sorted_norm)
    order_free = fuzz.token_sort_ratio(query.norm, candidate.norm) / 100.0
    phonetic = distance.Indel.normalized_similarity(query.phon_norm, candidate.phon_norm)
    stem = distance.Indel.normalized_similarity(query.stem_norm, candidate.stem_norm)
    return 0.25 * raw + 0.15 * order_free + 0.25 * phonetic + 0.35 * stem


@dataclass
class _CatalogIndex:
    targets: dict[str, CatalogEntry]
    forms: list[_PreparedForm]


def _build_catalog_index(entries: Iterable[CatalogEntry]) -> _CatalogIndex:
    targets: dict[str, CatalogEntry] = {}
    forms: list[_PreparedForm] = []
    seen_forms: set[tuple[str, str]] = set()
    seen_keys: dict[tuple[str, object], str] = {}

    for entry in entries:
        target_key = normalize_exercise_key(entry.canonical)
        if not target_key:
            raise ValueError(f"Пустое каноническое название в справочнике: {entry.canonical!r}")
        if target_key in targets:
            raise ValueError(f"Дубликат упражнения в справочнике: {entry.canonical!r}")
        targets[target_key] = entry
        for raw_form in (entry.canonical, *entry.aliases):
            prepared = _prepare(
                raw_form,
                target_key=target_key,
                canonical_name=entry.canonical,
                existing_id=None,
                source="catalog",
            )
            if not prepared.norm:
                continue
            form_key = (target_key, prepared.norm)
            if form_key in seen_forms:
                continue
            seen_forms.add(form_key)
            for layer, key in (
                ("exact", prepared.norm),
                ("sorted", prepared.sorted_tokens),
                ("stem", prepared.stem_key),
            ):
                index_key = (layer, key)
                other_target = seen_keys.get(index_key)
                if other_target is not None and other_target != target_key:
                    raise ValueError(
                        "Конфликт в справочнике упражнений: "
                        f"{raw_form!r} ({entry.canonical!r}) и цель {other_target!r} "
                        f"совпадают в слое {layer!r}"
                    )
                seen_keys[index_key] = target_key
            forms.append(prepared)

    return _CatalogIndex(targets=targets, forms=forms)


_CATALOG_INDEX = _build_catalog_index(EXERCISE_CATALOG)


class ExerciseNameResolver:
    """Резолвер названий для одного пользователя.

    Экземпляр создаётся на одну операцию сохранения/пакетной обработки:
    он хранит существующие упражнения пользователя и обновляется после
    регистрации новых алиасов, чтобы последующие упражнения из того же
    сообщения уже учитывали их.
    """

    def __init__(self, existing: Iterable[ExistingExercise] = ()) -> None:
        self._existing_items: dict[str, ExistingExercise] = {}
        self._target_tags: dict[str, dict[str, frozenset[str]]] = {}
        for target_key, entry in _CATALOG_INDEX.targets.items():
            canonical_tokens = _tokenize(entry.canonical)
            self._target_tags[target_key] = _extract_tags(" ".join(sorted(canonical_tokens)))
        self._existing_forms: list[_PreparedForm] = []
        self._existing_seen_forms: set[tuple[str, str]] = set()
        self._existing_exact: dict[str, list[_PreparedForm]] = defaultdict(list)
        self._existing_sorted: dict[tuple[str, ...], list[_PreparedForm]] = defaultdict(list)
        self._existing_stem: dict[tuple[str, ...], list[_PreparedForm]] = defaultdict(list)
        self._catalog_exact: dict[str, list[_PreparedForm]] = defaultdict(list)
        self._catalog_sorted: dict[tuple[str, ...], list[_PreparedForm]] = defaultdict(list)
        self._catalog_stem: dict[tuple[str, ...], list[_PreparedForm]] = defaultdict(list)

        for prepared in _CATALOG_INDEX.forms:
            self._catalog_exact[prepared.norm].append(prepared)
            self._catalog_sorted[prepared.sorted_tokens].append(prepared)
            self._catalog_stem[prepared.stem_key].append(prepared)

        for item in existing:
            self.register_existing(item.id, item.name, *item.aliases)

    # ------------------------------------------------------------------
    # Регистрация упражнений/алиасов пользователя
    # ------------------------------------------------------------------

    def register_existing(self, existing_id: int, canonical_name: str, *aliases: str) -> None:
        """Добавляет/обновляет упражнение пользователя и его формы."""

        display_name = clean_display_name(canonical_name)
        target_key = normalize_exercise_key(display_name)
        if not target_key or not display_name:
            raise ValueError("Пустое название упражнения")

        current = self._existing_items.get(target_key)
        if current is None:
            current = ExistingExercise(id=existing_id, name=display_name, aliases=tuple(aliases))
        else:
            merged_aliases = tuple(dict.fromkeys((*current.aliases, *aliases)))
            current = ExistingExercise(id=existing_id, name=display_name, aliases=merged_aliases)
        self._existing_items[target_key] = current
        canonical_tokens = _tokenize(display_name)
        self._target_tags[target_key] = _extract_tags(" ".join(sorted(canonical_tokens)))

        for raw_form in (display_name, *aliases):
            self._add_existing_form(target_key, display_name, existing_id, raw_form)

    def register_alias(self, existing_id: int, canonical_name: str, alias: str) -> None:
        self.register_existing(existing_id, canonical_name, alias)

    def _add_existing_form(
        self,
        target_key: str,
        canonical_name: str,
        existing_id: int,
        raw_form: str,
    ) -> None:
        prepared = _prepare(
            raw_form,
            target_key=target_key,
            canonical_name=canonical_name,
            existing_id=existing_id,
            source="existing",
        )
        if not prepared.norm:
            return
        form_key = (target_key, prepared.norm)
        if form_key in self._existing_seen_forms:
            return
        self._existing_seen_forms.add(form_key)
        self._existing_forms.append(prepared)
        self._existing_exact[prepared.norm].append(prepared)
        self._existing_sorted[prepared.sorted_tokens].append(prepared)
        self._existing_stem[prepared.stem_key].append(prepared)

    # ------------------------------------------------------------------
    # Резолв
    # ------------------------------------------------------------------

    def _existing_target(self, target_key: str, catalog_name: str) -> tuple[str, int | None]:
        item = self._existing_items.get(target_key)
        if item is not None:
            return item.name, item.id
        return catalog_name, None

    def _resolve_from_existing_form(
        self,
        form: _PreparedForm,
        *,
        method: str,
        confidence: float,
    ) -> ExerciseResolution:
        item = self._existing_items.get(form.target_key)
        canonical = item.name if item else form.canonical_name
        existing_id = item.id if item else form.existing_id
        return ExerciseResolution(
            canonical_name=canonical,
            confidence=confidence,
            method=method,
            matched_existing_id=existing_id,
            matched_form=form.form,
        )

    def _resolve_from_catalog_form(
        self,
        form: _PreparedForm,
        *,
        method: str,
        confidence: float,
    ) -> ExerciseResolution:
        canonical, existing_id = self._existing_target(form.target_key, form.canonical_name)
        return ExerciseResolution(
            canonical_name=canonical,
            confidence=confidence,
            method=method,
            matched_existing_id=existing_id,
            matched_form=form.form,
        )

    def _exact_layers(self, query: _PreparedForm) -> ExerciseResolution | None:
        # 1. Точное нормализованное совпадение у пользователя, затем в справочнике.
        for form in self._existing_exact.get(query.norm, ()):
            return self._resolve_from_existing_form(form, method="existing_exact", confidence=1.0)
        for form in self._catalog_exact.get(query.norm, ()):
            return self._resolve_from_catalog_form(form, method="catalog_exact", confidence=1.0)

        # 2. Порядок слов не важен («лёжа жим» = «жим лёжа»).
        for form in self._existing_sorted.get(query.sorted_tokens, ()):
            return self._resolve_from_existing_form(form, method="existing_word_order", confidence=0.99)
        for form in self._catalog_sorted.get(query.sorted_tokens, ()):
            return self._resolve_from_catalog_form(form, method="catalog_word_order", confidence=0.99)

        # 3. Морфологические формы («становой тяги» = «становая тяга»).
        for form in self._existing_stem.get(query.stem_key, ()):
            return self._resolve_from_existing_form(form, method="existing_morphology", confidence=0.98)
        for form in self._catalog_stem.get(query.stem_key, ()):
            return self._resolve_from_catalog_form(form, method="catalog_morphology", confidence=0.98)
        return None

    def _candidate_forms(self) -> list[_PreparedForm]:
        # Пользовательские формы имеют приоритет над справочником при
        # одинаковом (цель, форма): подставляем existing_id/актуальное имя.
        candidates: dict[tuple[str, str], _PreparedForm] = {}
        for form in self._existing_forms:
            candidates[(form.target_key, form.norm)] = form
        for form in _CATALOG_INDEX.forms:
            key = (form.target_key, form.norm)
            if key in candidates:
                continue
            item = self._existing_items.get(form.target_key)
            if item is not None:
                candidates[key] = _PreparedForm(
                    target_key=form.target_key,
                    canonical_name=item.name,
                    existing_id=item.id,
                    source=form.source,
                    form=form.form,
                    norm=form.norm,
                    sorted_tokens=form.sorted_tokens,
                    sorted_norm=form.sorted_norm,
                    stem_key=form.stem_key,
                    stem_norm=form.stem_norm,
                    phon_norm=form.phon_norm,
                    tags=form.tags,
                )
            else:
                candidates[key] = form
        return list(candidates.values())

    def resolve(self, raw_name: str) -> ExerciseResolution:
        """Возвращает каноническое упражнение для сырого названия."""

        display = clean_display_name(raw_name)
        query = _prepare(
            raw_name,
            target_key="",
            canonical_name=display,
            existing_id=None,
            source="query",
        )
        if not query.norm:
            return ExerciseResolution(
                canonical_name=display,
                confidence=0.0,
                method="new",
                is_new=True,
                matched_form=None,
            )

        exact = self._exact_layers(query)
        if exact is not None:
            return exact

        # Нечёткий слой: считаем лучший кандидат на каждую цель.
        best_by_target: dict[str, tuple[float, _PreparedForm]] = {}
        for candidate in self._candidate_forms():
            # Сравниваем и с формой-алиасом, и с каноническим названием цели:
            # иначе запрос «разводка гантелей сидя» может совпасть с коротким
            # алиасом «разводка гантелей» упражнения «Разводка гантелей лёжа».
            if _tags_conflict(query.tags, candidate.tags):
                continue
            target_tags = self._target_tags.get(candidate.target_key)
            if target_tags and _tags_conflict(query.tags, target_tags):
                continue
            score = _similarity(query, candidate)
            current = best_by_target.get(candidate.target_key)
            if current is None or score > current[0]:
                best_by_target[candidate.target_key] = (score, candidate)

        ranked = sorted(
            best_by_target.values(),
            key=lambda item: (-item[0], item[1].canonical_name),
        )
        alternatives = tuple(
            (form.canonical_name, round(score, 3)) for score, form in ranked[:3]
        )

        if not ranked or ranked[0][0] < AUTO_MATCH_THRESHOLD:
            top_score = ranked[0][0] if ranked else 0.0
            return ExerciseResolution(
                canonical_name=display,
                confidence=round(top_score, 3),
                method="new",
                matched_existing_id=None,
                matched_form=None,
                is_new=True,
                alternatives=alternatives,
            )

        best_score, best_form = ranked[0]
        ambiguous = False
        if len(ranked) > 1:
            second_score, second_form = ranked[1]
            if (
                second_form.target_key != best_form.target_key
                and best_score - second_score < AMBIGUITY_MARGIN
                and second_score >= AUTO_MATCH_THRESHOLD - 0.03
            ):
                ambiguous = True

        if ambiguous:
            return ExerciseResolution(
                canonical_name=display,
                confidence=round(best_score, 3),
                method="new_ambiguous",
                matched_existing_id=None,
                matched_form=None,
                is_new=True,
                ambiguous=True,
                alternatives=alternatives,
            )

        alternative_targets = tuple(
            (form.canonical_name, round(score, 3))
            for score, form in ranked
            if form.target_key != best_form.target_key
        )[:3]
        if best_form.source == "existing":
            return ExerciseResolution(
                canonical_name=best_form.canonical_name,
                confidence=round(best_score, 3),
                method="existing_fuzzy",
                matched_existing_id=best_form.existing_id,
                matched_form=best_form.form,
                alternatives=alternative_targets,
            )
        return ExerciseResolution(
            canonical_name=best_form.canonical_name,
            confidence=round(best_score, 3),
            method="catalog_fuzzy",
            matched_existing_id=best_form.existing_id,
            matched_form=best_form.form,
            alternatives=alternative_targets,
        )


def resolve_exercise_name(
    raw_name: str,
    existing: Iterable[ExistingExercise] = (),
) -> ExerciseResolution:
    """Удобная обёртка для разового вызова без создания резолвера вручную."""

    return ExerciseNameResolver(existing).resolve(raw_name)
