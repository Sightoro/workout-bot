from __future__ import annotations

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

# Константа для pg_advisory_xact_lock: чтобы web и bot не создавали таблицы
# одновременно при первом старте.
_SCHEMA_LOCK_ID = 6102026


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


async def close_db() -> None:
    await engine.dispose()
