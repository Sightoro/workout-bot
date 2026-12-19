from __future__ import annotations

import calendar as calendar_module
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.exercise_resolver import (
    ExerciseNameResolver,
    ExistingExercise,
    clean_display_name,
    normalize_exercise_key,
)
from app.kinds import DEFAULT_KIND, GYM, WORKOUT_KINDS, get_kind_info
from app.models import CanonicalExercise, Exercise, ExerciseAlias, SetGroup, User, Workout
from app.parser import ParsedWorkout
from app.schemas import (
    CalendarDayOut,
    CalendarOut,
    ExerciseOut,
    SetGroupOut,
    UserOut,
    WorkoutListOut,
    WorkoutOut,
)


class WebUserResolutionError(RuntimeError):
    """В базе несколько пользователей, а WEB_TELEGRAM_USER_ID не задан."""


def _money(value: Decimal | float | int) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01")))


def serialize_user(user: User | None) -> UserOut | None:
    if user is None:
        return None
    return UserOut(
        telegram_user_id=user.telegram_user_id,
        username=user.username,
        first_name=user.first_name,
    )


def serialize_set_group(group: SetGroup) -> SetGroupOut:
    return SetGroupOut(
        weight_kg=_money(group.weight_kg),
        sets=group.sets,
        reps=group.reps,
        volume_kg=_money(group.weight_kg * group.sets * group.reps),
    )


def serialize_exercise(exercise: Exercise) -> ExerciseOut:
    groups = [serialize_set_group(group) for group in exercise.set_groups]
    return ExerciseOut(
        id=exercise.id,
        name=exercise.name,
        original_name=exercise.original_name,
        canonical_exercise_id=exercise.canonical_exercise_id,
        groups=groups,
        total_sets=sum(group.sets for group in exercise.set_groups),
        total_reps=sum(group.sets * group.reps for group in exercise.set_groups),
        total_volume_kg=_money(sum((group.volume_kg for group in exercise.set_groups), Decimal("0"))),
        max_weight_kg=_money(max((group.weight_kg for group in exercise.set_groups), default=Decimal("0"))),
    )


def serialize_workout(workout: Workout) -> WorkoutOut:
    exercises = [serialize_exercise(exercise) for exercise in workout.exercises]
    kind = normalize_kind(workout.kind)
    return WorkoutOut(
        id=workout.id,
        performed_on=workout.performed_on,
        source=workout.source,
        raw_text=workout.raw_text,
        created_at=workout.created_at,
        kind=kind,
        kind_label=get_kind_info(kind).label,
        note=workout.note,
        exercises=exercises,
        total_sets=sum(exercise.total_sets for exercise in exercises),
        total_volume_kg=_money(sum((exercise.total_volume_kg for exercise in exercises), 0.0)),
    )


def normalize_kind(kind: str | None) -> str:
    """Приводит вид тренировки к известному значению (неизвестное → зал)."""

    value = (kind or "").strip().lower()
    return value if value in WORKOUT_KINDS else GYM


async def upsert_telegram_user(
    session: AsyncSession,
    *,
    telegram_user_id: int,
    username: str | None,
    first_name: str | None,
) -> User:
    """Создаёт или обновляет пользователя по его Telegram id."""

    timezone_name = get_settings().app_timezone
    statement = (
        pg_insert(User)
        .values(
            telegram_user_id=telegram_user_id,
            username=username,
            first_name=first_name,
            timezone=timezone_name,
        )
        .on_conflict_do_update(
            index_elements=[User.telegram_user_id],
            set_={
                "username": username,
                "first_name": first_name,
                "timezone": timezone_name,
            },
        )
        .returning(User.id)
    )
    user_id = (await session.execute(statement)).scalar_one()
    await session.commit()
    user = await session.get(User, user_id)
    assert user is not None
    return user


async def load_exercise_library(
    session: AsyncSession,
    user_id: int,
) -> tuple[list[ExistingExercise], dict[str, CanonicalExercise]]:
    """Загружает канонические упражнения и алиасы пользователя для резолвера."""

    statement = (
        select(CanonicalExercise)
        .where(CanonicalExercise.user_id == user_id)
        .options(selectinload(CanonicalExercise.aliases))
        .order_by(CanonicalExercise.id)
    )
    canonicals = list((await session.execute(statement)).scalars().unique())
    by_key = {canonical.name_key: canonical for canonical in canonicals}
    library = [
        ExistingExercise(
            id=canonical.id,
            name=canonical.name,
            aliases=tuple(alias.alias for alias in canonical.aliases),
        )
        for canonical in canonicals
    ]
    return library, by_key


async def _get_or_create_canonical(
    session: AsyncSession,
    *,
    user_id: int,
    name: str,
    name_key: str,
) -> CanonicalExercise:
    display_name = (clean_display_name(name) or "Упражнение")[:200]
    key = (name_key or normalize_exercise_key(display_name))[:200]
    statement = (
        pg_insert(CanonicalExercise)
        .values(user_id=user_id, name=display_name, name_key=key)
        .on_conflict_do_nothing(index_elements=[CanonicalExercise.user_id, CanonicalExercise.name_key])
        .returning(CanonicalExercise.id)
    )
    canonical_id = (await session.execute(statement)).scalar_one_or_none()
    if canonical_id is None:
        canonical_id = (
            await session.execute(
                select(CanonicalExercise.id).where(
                    CanonicalExercise.user_id == user_id,
                    CanonicalExercise.name_key == key,
                )
            )
        ).scalar_one()
    canonical = await session.get(CanonicalExercise, canonical_id)
    if canonical is None:  # pragma: no cover - защита от неожиданного состояния
        raise RuntimeError("Не удалось получить каноническое упражнение")
    return canonical


async def _ensure_exercise_alias(
    session: AsyncSession,
    *,
    user_id: int,
    canonical: CanonicalExercise,
    raw_name: str,
) -> None:
    alias_display = (clean_display_name(raw_name) or canonical.name)[:255]
    alias_key = normalize_exercise_key(raw_name)[:255]
    if not alias_key or alias_key == canonical.name_key:
        return
    statement = (
        pg_insert(ExerciseAlias)
        .values(
            user_id=user_id,
            canonical_exercise_id=canonical.id,
            alias=alias_display,
            alias_key=alias_key,
        )
        .on_conflict_do_nothing(index_elements=[ExerciseAlias.user_id, ExerciseAlias.alias_key])
    )
    await session.execute(statement)


async def _create_workout(
    session: AsyncSession,
    *,
    user: User,
    parsed: ParsedWorkout,
    raw_text: str,
    performed_on: date,
    source: str,
    kind: str | None = None,
    note: str | None = None,
    source_chat_id: int | None = None,
    source_message_id: int | None = None,
) -> Workout:
    """Готовит тренировку к сохранению в текущей транзакции (без commit)."""

    library, canonical_by_key = await load_exercise_library(session, user.id)
    resolver = ExerciseNameResolver(library)

    # Сначала резолвим все упражнения и склеиваем те, что указывают на одно
    # каноническое упражнение (например, «жим» и «жим штанги лёжа» в одном
    # сообщении).
    resolved: list[dict] = []
    resolved_position: dict[int, int] = {}

    for parsed_exercise in parsed.exercises:
        raw_name = parsed_exercise.name
        resolution = resolver.resolve(raw_name)
        canonical_key = normalize_exercise_key(resolution.canonical_name)
        canonical = canonical_by_key.get(canonical_key)
        if canonical is None and resolution.matched_existing_id is not None:
            canonical = await session.get(CanonicalExercise, resolution.matched_existing_id)
        if canonical is None:
            canonical = await _get_or_create_canonical(
                session,
                user_id=user.id,
                name=resolution.canonical_name,
                name_key=canonical_key,
            )
            canonical_by_key[canonical.name_key] = canonical

        await _ensure_exercise_alias(
            session,
            user_id=user.id,
            canonical=canonical,
            raw_name=raw_name,
        )
        # Добавляем алиас в память резолвера, чтобы следующие упражнения
        # из этого же сообщения уже учитывали новую связь.
        resolver.register_alias(canonical.id, canonical.name, raw_name)

        if canonical.id in resolved_position:
            resolved[resolved_position[canonical.id]]["groups"].extend(parsed_exercise.groups)
        else:
            resolved_position[canonical.id] = len(resolved)
            resolved.append(
                {
                    "canonical": canonical,
                    "original_name": (clean_display_name(raw_name) or canonical.name)[:200],
                    "groups": list(parsed_exercise.groups),
                }
            )

    resolved_kind = normalize_kind(kind or parsed.kind or DEFAULT_KIND)
    resolved_note = (note if note is not None else parsed.note) or None
    if resolved_note is not None:
        resolved_note = resolved_note[:500]

    workout = Workout(
        user_id=user.id,
        performed_on=performed_on,
        raw_text=raw_text.strip(),
        source=source,
        kind=resolved_kind,
        note=resolved_note,
        source_chat_id=source_chat_id,
        source_message_id=source_message_id,
    )
    for exercise_position, item in enumerate(resolved, start=1):
        canonical = item["canonical"]
        exercise = Exercise(
            name=canonical.name,
            name_key=canonical.name_key,
            original_name=item["original_name"],
            canonical_exercise_id=canonical.id,
            position=exercise_position,
        )
        for group_position, parsed_group in enumerate(item["groups"], start=1):
            exercise.set_groups.append(
                SetGroup(
                    position=group_position,
                    weight_kg=parsed_group.weight_kg,
                    sets=parsed_group.sets,
                    reps=parsed_group.reps,
                )
            )
        workout.exercises.append(exercise)

    session.add(workout)
    await session.flush()
    return workout


async def _load_workouts(
    session: AsyncSession,
    workout_ids: list[int],
) -> list[Workout]:
    if not workout_ids:
        return []
    statement = (
        select(Workout)
        .where(Workout.id.in_(workout_ids))
        .options(selectinload(Workout.exercises).selectinload(Exercise.set_groups))
    )
    loaded = {
        workout.id: workout
        for workout in (await session.execute(statement)).scalars().unique()
    }
    return [loaded[workout_id] for workout_id in workout_ids if workout_id in loaded]


async def save_workout(
    session: AsyncSession,
    *,
    user: User,
    parsed: ParsedWorkout,
    raw_text: str,
    performed_on: date,
    source: str = "text",
    kind: str | None = None,
    note: str | None = None,
    source_chat_id: int | None = None,
    source_message_id: int | None = None,
) -> Workout:
    """Сохраняет разобранную тренировку, канонизируя названия упражнений.

    «Жым лежа», «жим штанги лёжа» и «Жим лёжа» попадут в одно каноническое
    упражнение пользователя и в одну строку упражнения внутри тренировки;
    незнакомое название создаст новое каноническое упражнение. Подробности
    алгоритма — в `app/exercise_resolver.py`.
    """

    workout = await _create_workout(
        session,
        user=user,
        parsed=parsed,
        raw_text=raw_text,
        performed_on=performed_on,
        source=source,
        kind=kind,
        note=note,
        source_chat_id=source_chat_id,
        source_message_id=source_message_id,
    )
    workout_id = workout.id
    await session.commit()
    return (await _load_workouts(session, [workout_id]))[0]


async def find_workouts_by_message(
    session: AsyncSession,
    *,
    chat_id: int | None,
    message_id: int | None,
) -> list[Workout]:
    """Тренировки, сохранённые из конкретного сообщения Telegram."""

    if chat_id is None or message_id is None:
        return []
    statement = (
        select(Workout)
        .where(
            Workout.source_chat_id == chat_id,
            Workout.source_message_id == message_id,
        )
        .options(selectinload(Workout.exercises).selectinload(Exercise.set_groups))
        .order_by(Workout.id)
    )
    return list((await session.execute(statement)).scalars().unique())


@dataclass
class MessageSaveResult:
    saved: list[Workout] = field(default_factory=list)
    replaced: list[Workout] = field(default_factory=list)
    duplicate: bool = False

    @property
    def existing(self) -> list[Workout]:
        return self.replaced if self.replaced else self.saved


async def save_message_workouts(
    session: AsyncSession,
    *,
    user: User,
    items: list[tuple[ParsedWorkout, date]],
    raw_text: str,
    source: str = "text",
    chat_id: int | None = None,
    message_id: int | None = None,
    replace_existing: bool = False,
) -> MessageSaveResult:
    """Сохраняет все тренировки из одного сообщения одной транзакцией.

    * Если сообщение уже обрабатывалось (Telegram повторил доставку), при
      ``replace_existing=False`` возвращается ``duplicate=True`` и старые
      тренировки — дублей в дневнике не будет.
    * При редактировании сообщения (``replace_existing=True``) старые
      тренировки этого сообщения заменяются новыми.
    """

    existing: list[Workout] = []
    if chat_id is not None and message_id is not None:
        existing = await find_workouts_by_message(
            session, chat_id=chat_id, message_id=message_id
        )
    if existing and not replace_existing:
        # Ничего не меняем: сессия закроется без коммита.
        return MessageSaveResult(saved=[], replaced=existing, duplicate=True)

    for workout in existing:
        await session.delete(workout)
    if existing:
        await session.flush()

    created_ids: list[int] = []
    for parsed, performed_on in items:
        workout = await _create_workout(
            session,
            user=user,
            parsed=parsed,
            raw_text=raw_text,
            performed_on=performed_on,
            source=source,
            source_chat_id=chat_id,
            source_message_id=message_id,
        )
        created_ids.append(workout.id)
    await session.commit()
    saved = await _load_workouts(session, created_ids)
    return MessageSaveResult(saved=saved, replaced=existing, duplicate=False)


async def delete_last_workout(
    session: AsyncSession,
    *,
    user: User,
) -> Workout | None:
    """Удаляет последнюю добавленную тренировку пользователя (команда /undo)."""

    statement = (
        select(Workout)
        .where(Workout.user_id == user.id)
        .options(selectinload(Workout.exercises).selectinload(Exercise.set_groups))
        .order_by(Workout.created_at.desc(), Workout.id.desc())
        .limit(1)
    )
    workout = (await session.execute(statement)).scalars().unique().first()
    if workout is None:
        return None
    await session.delete(workout)
    await session.commit()
    return workout


async def resolve_web_user(
    session: AsyncSession,
    telegram_user_id: int | None = None,
) -> User | None:
    """Определяет, чей дневник показывать в веб-интерфейсе.

    Приоритет: параметр запроса → WEB_TELEGRAM_USER_ID → единственный
    пользователь в базе. Если пользователей несколько, а явный id не задан,
    возвращаем ошибку, чтобы не показывать чужие данные.
    """

    configured_id = telegram_user_id if telegram_user_id is not None else get_settings().web_user_id
    if configured_id is not None:
        statement = select(User).where(User.telegram_user_id == configured_id)
        return (await session.execute(statement)).scalar_one_or_none()

    users = list((await session.execute(select(User).order_by(User.id).limit(2))).scalars())
    if not users:
        return None
    if len(users) == 1:
        return users[0]
    raise WebUserResolutionError(
        "В базе несколько пользователей. Укажите WEB_TELEGRAM_USER_ID или параметр ?user=<telegram_id>."
    )


async def list_workouts(
    session: AsyncSession,
    *,
    user: User | None,
    limit: int,
    offset: int,
    performed_on: date | None = None,
) -> WorkoutListOut:
    if user is None:
        return WorkoutListOut(items=[], total=0, limit=limit, offset=offset, user=None)

    filters = [Workout.user_id == user.id]
    if performed_on is not None:
        filters.append(Workout.performed_on == performed_on)

    total = int(
        (
            await session.execute(select(func.count(Workout.id)).where(*filters))
        ).scalar_one()
    )

    statement = (
        select(Workout)
        .where(*filters)
        .options(selectinload(Workout.exercises).selectinload(Exercise.set_groups))
        .order_by(Workout.performed_on.desc(), Workout.created_at.desc(), Workout.id.desc())
        .limit(limit)
        .offset(offset)
    )
    workouts = list((await session.execute(statement)).scalars().unique())
    return WorkoutListOut(
        items=[serialize_workout(workout) for workout in workouts],
        total=total,
        limit=limit,
        offset=offset,
        user=serialize_user(user),
    )


async def get_calendar(
    session: AsyncSession,
    *,
    user: User | None,
    year: int,
    month: int,
) -> CalendarOut:
    if user is None:
        return CalendarOut(
            year=year,
            month=month,
            days=[],
            total_workouts=0,
            total_volume_kg=0.0,
            kind_totals={},
            user=None,
        )

    month_start = date(year, month, 1)
    days_in_month = calendar_module.monthrange(year, month)[1]
    next_month_start = date(year + (month == 12), (month % 12) + 1, 1)

    workout_volume = (
        select(
            Exercise.workout_id.label("workout_id"),
            func.coalesce(func.sum(SetGroup.weight_kg * SetGroup.sets * SetGroup.reps), 0).label(
                "volume"
            ),
        )
        .join(SetGroup, SetGroup.exercise_id == Exercise.id)
        .group_by(Exercise.workout_id)
        .subquery()
    )

    statement = (
        select(
            Workout.performed_on.label("day"),
            Workout.kind.label("kind"),
            func.count(Workout.id).label("workouts"),
            func.coalesce(func.sum(workout_volume.c.volume), 0).label("volume"),
        )
        .outerjoin(workout_volume, workout_volume.c.workout_id == Workout.id)
        .where(
            Workout.user_id == user.id,
            Workout.performed_on >= month_start,
            Workout.performed_on <= date(year, month, days_in_month),
            Workout.performed_on < next_month_start,
        )
        .group_by(Workout.performed_on, Workout.kind)
        .order_by(Workout.performed_on)
    )
    rows = (await session.execute(statement)).all()

    by_day: dict[date, dict] = {}
    kind_totals: dict[str, int] = {}
    for row in rows:
        count = int(row.workouts)
        kind = normalize_kind(row.kind)
        day = by_day.setdefault(
            row.day,
            {"workouts": 0, "volume": Decimal("0"), "kinds": {}},
        )
        day["workouts"] += count
        day["volume"] += Decimal(str(row.volume))
        day["kinds"][kind] = day["kinds"].get(kind, 0) + count
        kind_totals[kind] = kind_totals.get(kind, 0) + count

    days = [
        CalendarDayOut(
            date=day_date,
            workouts=info["workouts"],
            volume_kg=_money(info["volume"]),
            kinds=info["kinds"],
        )
        for day_date, info in sorted(by_day.items())
    ]
    return CalendarOut(
        year=year,
        month=month,
        days=days,
        total_workouts=sum(day.workouts for day in days),
        total_volume_kg=_money(sum((day.volume_kg for day in days), 0.0)),
        kind_totals=kind_totals,
        user=serialize_user(user),
    )
