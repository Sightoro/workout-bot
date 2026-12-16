"""Одноразовая (идемпотентная) канонизация уже сохранённых упражнений.

Нужна при обновлении существующей базы: старые строки `exercises` получают
`canonical_exercise_id`, `original_name` и каноническое отображаемое имя.
Одинаковые по смыслу упражнения внутри одной тренировки склеиваются в одну
строку с сохранением всех блоков подходов. Запускается из `app.db.init_db`
под advisory-lock, поэтому web и bot не мешают друг другу.
"""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select, text
from sqlalchemy.orm import selectinload

from app.db import SessionFactory
from app.exercise_resolver import (
    ExerciseNameResolver,
    ExistingExercise,
    clean_display_name,
    normalize_exercise_key,
)
from app.models import CanonicalExercise, Exercise, ExerciseAlias, Workout

_BACKFILL_LOCK_ID = 6102027


async def backfill_exercise_canonicalization() -> int:
    """Канонизирует старые упражнения; возвращает число обработанных строк."""

    async with SessionFactory() as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": _BACKFILL_LOCK_ID},
        )

        rows = (
            await session.execute(
                select(Exercise, Workout.user_id)
                .join(Workout, Workout.id == Exercise.workout_id)
                .where(Exercise.canonical_exercise_id.is_(None))
                .options(selectinload(Exercise.set_groups))
                .order_by(
                    Workout.user_id,
                    Workout.performed_on,
                    Exercise.workout_id,
                    Exercise.position,
                    Exercise.id,
                )
            )
        ).all()

        if not rows:
            await session.commit()
            return 0

        by_user: dict[int, list[Exercise]] = defaultdict(list)
        for exercise, user_id in rows:
            by_user[user_id].append(exercise)

        processed = 0

        for user_id, unlinked in by_user.items():
            canonicals = list(
                (
                    await session.execute(
                        select(CanonicalExercise)
                        .where(CanonicalExercise.user_id == user_id)
                        .options(selectinload(CanonicalExercise.aliases))
                        .order_by(CanonicalExercise.id)
                    )
                )
                .scalars()
                .unique()
            )
            canonical_by_key = {canonical.name_key: canonical for canonical in canonicals}
            canonical_by_id = {canonical.id: canonical for canonical in canonicals}
            alias_keys = {
                alias.alias_key for canonical in canonicals for alias in canonical.aliases
            }
            resolver = ExerciseNameResolver(
                ExistingExercise(
                    id=canonical.id,
                    name=canonical.name,
                    aliases=tuple(alias.alias for alias in canonical.aliases),
                )
                for canonical in canonicals
            )
            affected_workouts: set[int] = set()

            for exercise in unlinked:
                raw_name = exercise.name
                resolution = resolver.resolve(raw_name)
                key = normalize_exercise_key(resolution.canonical_name)[:200]
                canonical = canonical_by_key.get(key)
                if canonical is None and resolution.matched_existing_id is not None:
                    canonical = canonical_by_id.get(resolution.matched_existing_id)
                if canonical is None:
                    display = (clean_display_name(resolution.canonical_name) or "Упражнение")[:200]
                    canonical = CanonicalExercise(
                        user_id=user_id,
                        name=display,
                        name_key=(key or normalize_exercise_key(display))[:200],
                    )
                    session.add(canonical)
                    await session.flush()
                    canonical_by_key[canonical.name_key] = canonical
                    canonical_by_id[canonical.id] = canonical

                alias_display = (clean_display_name(raw_name) or canonical.name)[:255]
                alias_key = normalize_exercise_key(raw_name)[:255]
                if alias_key and alias_key != canonical.name_key and alias_key not in alias_keys:
                    session.add(
                        ExerciseAlias(
                            user_id=user_id,
                            canonical_exercise_id=canonical.id,
                            alias=alias_display,
                            alias_key=alias_key,
                        )
                    )
                    alias_keys.add(alias_key)
                    await session.flush()

                resolver.register_alias(canonical.id, canonical.name, raw_name)
                exercise.canonical_exercise_id = canonical.id
                if exercise.original_name is None:
                    exercise.original_name = raw_name[:200]
                affected_workouts.add(exercise.workout_id)
                processed += 1

            await session.flush()

            # Склеиваем дубли внутри одной тренировки (например, старые
            # «Жим лёжа» и «Жим штанги лёжа» в одном сообщении).
            for workout_id in sorted(affected_workouts):
                workout_exercises = list(
                    (
                        await session.execute(
                            select(Exercise)
                            .where(Exercise.workout_id == workout_id)
                            .options(selectinload(Exercise.set_groups))
                            .order_by(Exercise.position, Exercise.id)
                        )
                    )
                    .scalars()
                    .unique()
                )
                grouped: dict[int, list[Exercise]] = defaultdict(list)
                for exercise in workout_exercises:
                    if exercise.canonical_exercise_id is not None:
                        grouped[exercise.canonical_exercise_id].append(exercise)

                for canonical_id, exercises in grouped.items():
                    canonical = canonical_by_id.get(canonical_id)
                    if canonical is None:
                        canonical = await session.get(CanonicalExercise, canonical_id)
                    if canonical is None:  # pragma: no cover
                        continue

                    keeper = exercises[0]
                    if len(exercises) > 1:
                        next_position = max(
                            (group.position for group in keeper.set_groups), default=0
                        ) + 1
                        for duplicate in exercises[1:]:
                            for group in sorted(list(duplicate.set_groups), key=lambda g: g.position):
                                group.exercise = keeper
                                group.position = next_position
                                next_position += 1
                            await session.flush()
                            await session.delete(duplicate)
                        await session.flush()

                    keeper.name = canonical.name
                    keeper.name_key = canonical.name_key
                    keeper.canonical_exercise_id = canonical.id
                    if keeper.original_name is None:
                        keeper.original_name = keeper.name

                await session.flush()

        await session.commit()
        return processed
