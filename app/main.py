from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import close_db, get_session, init_db
from app.schemas import CalendarOut, HealthOut, WorkoutListOut
from app.services import (
    WebUserResolutionError,
    get_calendar,
    list_workouts,
    resolve_web_user,
)

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Проверяем настройки времени ещё на старте, чтобы не получить ошибку позже.
    _ = settings.timezone
    _ = settings.web_user_id
    await init_db()
    logger.info("Веб-сервер запущен, схема БД готова")
    yield
    await close_db()


app = FastAPI(
    title="Подход — дневник тренировок",
    description="Веб-интерфейс и API дневника тренировок",
    version="1.0.0",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health", response_model=HealthOut, tags=["service"])
async def health(session: Annotated[AsyncSession, Depends(get_session)]) -> HealthOut:
    await session.execute(text("SELECT 1"))
    return HealthOut(status="ok", database="ok")


async def _web_user(session: AsyncSession, telegram_user_id: int | None):
    try:
        return await resolve_web_user(session, telegram_user_id)
    except WebUserResolutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/workouts", response_model=WorkoutListOut, tags=["workouts"])
async def workouts_endpoint(
    session: Annotated[AsyncSession, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=100, description="Сколько тренировок вернуть")] = 30,
    offset: Annotated[int, Query(ge=0, description="Смещение для пагинации")] = 0,
    day: Annotated[
        date | None,
        Query(alias="date", description="Фильтр по дате тренировки (YYYY-MM-DD)"),
    ] = None,
    telegram_user_id: Annotated[
        int | None,
        Query(gt=0, description="Telegram id пользователя (если в базе их несколько)"),
    ] = None,
) -> WorkoutListOut:
    user = await _web_user(session, telegram_user_id)
    return await list_workouts(
        session,
        user=user,
        limit=limit,
        offset=offset,
        performed_on=day,
    )


@app.get("/api/calendar", response_model=CalendarOut, tags=["workouts"])
async def calendar_endpoint(
    session: Annotated[AsyncSession, Depends(get_session)],
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    telegram_user_id: Annotated[
        int | None,
        Query(gt=0, description="Telegram id пользователя (если в базе их несколько)"),
    ] = None,
) -> CalendarOut:
    user = await _web_user(session, telegram_user_id)
    now = datetime.now(get_settings().timezone)
    resolved_year = year if year is not None else now.year
    resolved_month = month if month is not None else now.month
    return await get_calendar(
        session,
        user=user,
        year=resolved_year,
        month=resolved_month,
    )
