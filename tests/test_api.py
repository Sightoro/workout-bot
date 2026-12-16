"""Интеграционные тесты API с настоящим PostgreSQL.

Запуск:
    TEST_DATABASE_URL=postgresql+asyncpg://workout:workout@localhost:5432/workout_test \
        pytest -q tests/test_api.py

Без TEST_DATABASE_URL модуль пропускается, чтобы unit-тесты работали без базы.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()
if not TEST_DATABASE_URL:
    pytest.skip(
        "Интеграционные тесты пропущены: задайте TEST_DATABASE_URL (отдельную тестовую БД).",
        allow_module_level=True,
    )

from app.config import get_settings  # noqa: E402
from app.db import SessionFactory, engine, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.parser import parse_workout  # noqa: E402
from app.services import save_workout, upsert_telegram_user  # noqa: E402

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def clean_database() -> AsyncIterator[None]:
    await init_db()
    async with engine.begin() as connection:
        await connection.execute(
            text("TRUNCATE TABLE set_groups, exercises, workouts, users RESTART IDENTITY CASCADE")
        )
    settings = get_settings()
    previous_web_user = settings.web_telegram_user_id
    settings.web_telegram_user_id = ""
    try:
        yield
    finally:
        settings.web_telegram_user_id = previous_web_user


def make_client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


async def add_workout(
    *,
    telegram_user_id: int,
    performed_on: str,
    text: str,
    username: str | None = "tester",
    first_name: str | None = "Тест",
    source: str = "text",
) -> None:
    from datetime import date

    async with SessionFactory() as session:
        user = await upsert_telegram_user(
            session,
            telegram_user_id=telegram_user_id,
            username=username,
            first_name=first_name,
        )
        parsed = parse_workout(text)
        await save_workout(
            session,
            user=user,
            parsed=parsed,
            raw_text=text,
            performed_on=date.fromisoformat(performed_on),
            source=source,
        )


async def test_health_and_empty_database() -> None:
    async with make_client() as client:
        health = await client.get("/api/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok", "database": "ok"}

        workouts = await client.get("/api/workouts")
        assert workouts.status_code == 200
        assert workouts.json() == {
            "items": [],
            "total": 0,
            "limit": 30,
            "offset": 0,
            "user": None,
        }

        calendar = await client.get("/api/calendar", params={"year": 2026, "month": 12})
        assert calendar.status_code == 200
        assert calendar.json() == {
            "year": 2026,
            "month": 12,
            "days": [],
            "total_workouts": 0,
            "total_volume_kg": 0.0,
            "user": None,
        }


async def test_workouts_calendar_filter_pagination() -> None:
    await add_workout(
        telegram_user_id=101,
        performed_on="2026-12-01",
        text="Жим лёжа 80 на 1 на 6, затем 90 на 2 по 3\nПриседания 100x5x5",
    )
    await add_workout(
        telegram_user_id=101,
        performed_on="2026-12-01",
        text="Становая тяга 120x5x3",
        source="voice",
    )
    await add_workout(
        telegram_user_id=101,
        performed_on="2026-12-15",
        text="Жим лёжа 85x6x3\nПриседания 105x5x4",
    )

    async with make_client() as client:
        response = await client.get("/api/workouts")
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 3
        assert payload["limit"] == 30
        assert payload["offset"] == 0
        assert payload["user"]["telegram_user_id"] == 101
        assert payload["user"]["username"] == "tester"

        items = payload["items"]
        assert [item["performed_on"] for item in items] == [
            "2026-12-15",
            "2026-12-01",
            "2026-12-01",
        ]
        # Более поздняя по created_at тренировка за 1 декабря идёт первой.
        assert items[1]["source"] == "voice"
        assert items[1]["exercises"][0]["name"] == "Становая тяга"
        assert items[1]["total_volume_kg"] == 1800.0

        # Упражнение с несколькими блоками веса остаётся одной записью.
        december_first = next(item for item in items if item["source"] == "text" and item["performed_on"] == "2026-12-01")
        assert [exercise["name"] for exercise in december_first["exercises"]] == [
            "Жим лёжа",
            "Приседания",
        ]
        bench = december_first["exercises"][0]
        assert [(g["weight_kg"], g["sets"], g["reps"], g["volume_kg"]) for g in bench["groups"]] == [
            (80.0, 1, 6, 480.0),
            (90.0, 2, 3, 540.0),
        ]
        assert bench["total_sets"] == 3
        assert bench["total_reps"] == 12
        assert bench["total_volume_kg"] == 1020.0
        assert bench["max_weight_kg"] == 90.0
        assert december_first["total_sets"] == 8
        assert december_first["total_volume_kg"] == 3520.0

        # Календарь: несколько тренировок в один день суммируются.
        calendar = (await client.get("/api/calendar", params={"year": 2026, "month": 12})).json()
        assert calendar["days"] == [
            {"date": "2026-12-01", "workouts": 2, "volume_kg": 5320.0},
            {"date": "2026-12-15", "workouts": 1, "volume_kg": 3630.0},
        ]
        assert calendar["total_workouts"] == 3
        assert calendar["total_volume_kg"] == 8950.0
        assert calendar["user"]["telegram_user_id"] == 101

        november = (await client.get("/api/calendar", params={"year": 2026, "month": 11})).json()
        assert november["days"] == []
        assert november["total_workouts"] == 0
        assert november["total_volume_kg"] == 0.0

        # Фильтр по дню.
        filtered = (await client.get("/api/workouts", params={"date": "2026-12-01"})).json()
        assert filtered["total"] == 2
        assert len(filtered["items"]) == 2
        assert {item["performed_on"] for item in filtered["items"]} == {"2026-12-01"}

        # Пагинация без дублей и пропусков.
        page1 = (await client.get("/api/workouts", params={"limit": 2, "offset": 0})).json()
        page2 = (await client.get("/api/workouts", params={"limit": 2, "offset": 2})).json()
        assert page1["total"] == 3 and page2["total"] == 3
        assert len(page1["items"]) == 2
        assert len(page2["items"]) == 1
        ids = [item["id"] for item in page1["items"] + page2["items"]]
        assert len(set(ids)) == 3

        # Некорректные параметры.
        assert (await client.get("/api/calendar", params={"year": 2026, "month": 13})).status_code == 422
        assert (await client.get("/api/workouts", params={"limit": 0})).status_code == 422


async def test_multiple_users_require_explicit_choice() -> None:
    await add_workout(
        telegram_user_id=101,
        performed_on="2026-12-01",
        text="Приседания 100x5x5",
        username="first",
    )
    await add_workout(
        telegram_user_id=202,
        performed_on="2026-12-02",
        text="Жим лёжа 80x6x3",
        username="second",
    )

    async with make_client() as client:
        ambiguous = await client.get("/api/workouts")
        assert ambiguous.status_code == 409
        assert "несколько пользователей" in ambiguous.json()["detail"]

        first = (await client.get("/api/workouts", params={"telegram_user_id": 101})).json()
        assert first["total"] == 1
        assert first["user"]["username"] == "first"
        assert first["items"][0]["exercises"][0]["name"] == "Приседания"

        second = (await client.get("/api/workouts", params={"telegram_user_id": 202})).json()
        assert second["total"] == 1
        assert second["user"]["username"] == "second"

        calendar = (
            await client.get("/api/calendar", params={"year": 2026, "month": 12, "telegram_user_id": 202})
        ).json()
        assert [day["date"] for day in calendar["days"]] == ["2026-12-02"]
        assert calendar["total_workouts"] == 1

        # Явно настроенный пользователь по умолчанию.
        get_settings().web_telegram_user_id = "202"
        default_user = (await client.get("/api/workouts")).json()
        assert default_user["user"]["telegram_user_id"] == 202
        override = (await client.get("/api/workouts", params={"telegram_user_id": 101})).json()
        assert override["user"]["telegram_user_id"] == 101

        # Несуществующий пользователь — пустой дневник, а не чужие данные.
        unknown = (await client.get("/api/workouts", params={"telegram_user_id": 999})).json()
        assert unknown["items"] == []
        assert unknown["total"] == 0
        assert unknown["user"] is None


async def test_single_user_is_resolved_automatically() -> None:
    await add_workout(
        telegram_user_id=303,
        performed_on="2026-12-16",
        text="Приседания 120x3x3",
    )
    async with make_client() as client:
        payload = (await client.get("/api/workouts")).json()
        assert payload["user"]["telegram_user_id"] == 303
        assert payload["total"] == 1
        calendar = (await client.get("/api/calendar", params={"year": 2026, "month": 12})).json()
        assert calendar["total_workouts"] == 1
        assert calendar["total_volume_kg"] == 1080.0


async def test_decimal_weights_are_stored_and_returned() -> None:
    await add_workout(
        telegram_user_id=404,
        performed_on="2026-12-10",
        text="Жим лёжа 82,5x5x3",
    )
    async with make_client() as client:
        payload = (await client.get("/api/workouts")).json()
        group = payload["items"][0]["exercises"][0]["groups"][0]
        assert group == {"weight_kg": 82.5, "sets": 3, "reps": 5, "volume_kg": 1237.5}
        assert payload["items"][0]["raw_text"] == "Жим лёжа 82,5x5x3"
