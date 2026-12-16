from __future__ import annotations

import calendar as calendar_module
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
    return WorkoutOut(
        id=workout.id,
        performed_on=workout.performed_on,
        source=workout.source,
        raw_text=workout.raw_text,
        created_at=workout.created_at,
        exercises=exercises,
        total_sets=sum(exercise.total_sets for exercise in exercises),
        total_volume_kg=_money(sum((exercise.total_volume_kg for exercise in exercises), 0.0)),
    )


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


async def save_workout(
    session: AsyncSession,
    *,
    user: User,
    parsed: ParsedWorkout,
    raw_text: str,
    performed_on: date,
    source: str = "text",
) -> Workout:
    """Сохраняет разобранную тренировку, канонизируя названия упражнений.

    «Жым лежа», «жим штанги лёжа» и «Жим лёжа» попадут в одно каноническое
    упражнение пользователя и в одну строку упражнения внутри тренировки;
    незнакомое название создаст новое каноническое упражнение. Подробности
    алгоритма — в `app/exercise_resolver.py`.
    """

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

    workout = Workout(
        user_id=user.id,
        performed_on=performed_on,
        raw_text=raw_text.strip(),
        source=source,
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
    await session.commit()

    # Перечитываем одним запросом вместе с упражнениями и блоками подходов:
    # так объект гарантированно содержит id, created_at и все связи.
    statement = (
        select(Workout)
        .where(Workout.id == workout.id)
        .options(selectinload(Workout.exercises).selectinload(Exercise.set_groups))
    )
    return (await session.execute(statement)).scalar_one()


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
        .group_by(Workout.performed_on)
        .order_by(Workout.performed_on)
    )
    rows = (await session.execute(statement)).all()

    days = [
        CalendarDayOut(date=row.day, workouts=int(row.workouts), volume_kg=_money(row.volume))
        for row in rows
    ]
    return CalendarOut(
        year=year,
        month=month,
        days=days,
        total_workouts=sum(day.workouts for day in days),
        total_volume_kg=_money(sum((day.volume_kg for day in days), 0.0)),
        user=serialize_user(user),
    )
