from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings
from app.models import Base

engine = create_async_engine(
    settings.sqlalchemy_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)

SessionFactory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

logger = logging.getLogger(__name__)

# Константа для pg_advisory_xact_lock: чтобы web и bot не создавали таблицы
# одновременно при первом старте.
_SCHEMA_LOCK_ID = 6102026

# Идемпотентные доработки схемы для баз, созданных до появления канонизации
# упражнений. На свежей базе колонки уже созданы через create_all.
_INCREMENTAL_DDL = (
    "ALTER TABLE exercises ADD COLUMN IF NOT EXISTS original_name VARCHAR(200)",
    "ALTER TABLE exercises ADD COLUMN IF NOT EXISTS canonical_exercise_id BIGINT",
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = 'fk_exercises_canonical_exercise'
        ) THEN
            ALTER TABLE exercises
                ADD CONSTRAINT fk_exercises_canonical_exercise
                FOREIGN KEY (canonical_exercise_id)
                REFERENCES canonical_exercises (id)
                ON DELETE SET NULL;
        END IF;
    END
    $$;
    """,
    "CREATE INDEX IF NOT EXISTS ix_exercises_canonical_exercise_id "
    "ON exercises (canonical_exercise_id)",
    # Виды тренировок, заметки и привязка к сообщению Telegram.
    "ALTER TABLE workouts ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'gym'",
    "ALTER TABLE workouts ADD COLUMN IF NOT EXISTS note VARCHAR(500)",
    "ALTER TABLE workouts ADD COLUMN IF NOT EXISTS source_chat_id BIGINT",
    "ALTER TABLE workouts ADD COLUMN IF NOT EXISTS source_message_id BIGINT",
    "CREATE INDEX IF NOT EXISTS ix_workouts_source_message "
    "ON workouts (source_chat_id, source_message_id)",
    # Собственный вес — это 0 кг: ослабляем check-ограничение веса.
    "ALTER TABLE set_groups DROP CONSTRAINT IF EXISTS ck_set_groups_weight_positive",
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = 'ck_set_groups_weight_nonnegative'
        ) THEN
            ALTER TABLE set_groups
                ADD CONSTRAINT ck_set_groups_weight_nonnegative
                CHECK (weight_kg >= 0);
        END IF;
    END
    $$;
    """,
)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionFactory() as session:
        yield session


async def init_db() -> None:
    """Создаёт таблицы, если их ещё нет (идемпотентно и безопасно при гонке)."""

    async with engine.begin() as connection:
        await connection.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": _SCHEMA_LOCK_ID},
        )
        await connection.run_sync(Base.metadata.create_all)
        for statement in _INCREMENTAL_DDL:
            await connection.execute(text(statement))

    # Канонизация старых упражнений (если база существовала до обновления).
    # Локальный импорт, чтобы избежать циклической зависимости db ↔ backfill.
    from app.exercise_backfill import backfill_exercise_canonicalization

    processed = await backfill_exercise_canonicalization()
    if processed:
        logger.info("Канонизировано старых упражнений: %s", processed)


async def close_db() -> None:
    await engine.dispose()
