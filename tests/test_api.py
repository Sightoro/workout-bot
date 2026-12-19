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
from sqlalchemy import select, text
from sqlalchemy.orm import selectinload

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()
if not TEST_DATABASE_URL:
    pytest.skip(
        "Интеграционные тесты пропущены: задайте TEST_DATABASE_URL (отдельную тестовую БД).",
        allow_module_level=True,
    )

from app.config import get_settings  # noqa: E402
from app.db import SessionFactory, engine, init_db  # noqa: E402
from app.exercise_backfill import backfill_exercise_canonicalization  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    CanonicalExercise,
    Exercise,
    ExerciseAlias,
    SetGroup,
    User,
    Workout,
)
from app.parser import parse_workout  # noqa: E402
from app.services import save_workout, upsert_telegram_user  # noqa: E402

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(autouse=True)
async def clean_database() -> AsyncIterator[None]:
    await init_db()
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE TABLE exercise_aliases, canonical_exercises, set_groups, "
                "exercises, workouts, users RESTART IDENTITY CASCADE"
            )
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
            "kind_totals": {},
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
            {"date": "2026-12-01", "workouts": 2, "volume_kg": 5320.0, "kinds": {"gym": 2}},
            {"date": "2026-12-15", "workouts": 1, "volume_kg": 3630.0, "kinds": {"gym": 1}},
        ]
        assert calendar["total_workouts"] == 3
        assert calendar["total_volume_kg"] == 8950.0
        assert calendar["kind_totals"] == {"gym": 3}
        assert calendar["user"]["telegram_user_id"] == 101
        # Старые тренировки без вида считаются залом (обратная совместимость).
        assert items[0]["kind"] == "gym"
        assert items[0]["kind_label"] == "Зал"
        assert items[0]["note"] is None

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


async def test_synonyms_typos_and_custom_aliases_share_canonical_exercise() -> None:
    await add_workout(
        telegram_user_id=505,
        performed_on="2026-12-01",
        text=(
            "Жым лежа 80x6x2\n"
            "Жим штанги лёжа 85 на 1 на 5\n"
            "Присед 100x5x3\n"
            "Тяга Смита 60x10x3"
        ),
    )
    await add_workout(
        telegram_user_id=505,
        performed_on="2026-12-05",
        text=(
            "жим лежа 90x5x3\n"
            "приседания 105 на 2 по 5\n"
            "Тяга Смитта 65x8x3"
        ),
    )

    async with SessionFactory() as session:
        user_id = (
            await session.execute(select(User.id).where(User.telegram_user_id == 505))
        ).scalar_one()
        canonicals = list(
            (
                await session.execute(
                    select(CanonicalExercise)
                    .where(CanonicalExercise.user_id == user_id)
                    .order_by(CanonicalExercise.name)
                )
            )
            .scalars()
            .all()
        )
        assert [item.name for item in canonicals] == ["Жим лёжа", "Приседания", "Тяга Смита"]

        alias_rows = list(
            (
                await session.execute(
                    select(ExerciseAlias, CanonicalExercise.name)
                    .join(
                        CanonicalExercise,
                        CanonicalExercise.id == ExerciseAlias.canonical_exercise_id,
                    )
                    .where(ExerciseAlias.user_id == user_id)
                )
            ).all()
        )
        alias_map = {alias.alias_key: canonical_name for alias, canonical_name in alias_rows}
        assert alias_map["жым лежа"] == "Жим лёжа"
        assert alias_map["жим штанги лежа"] == "Жим лёжа"
        assert alias_map["присед"] == "Приседания"
        assert alias_map["тяга смитта"] == "Тяга Смита"
        # Точное каноническое название не дублируется как алиас.
        assert "жим лежа" not in alias_map

    async with make_client() as client:
        payload = (await client.get("/api/workouts")).json()
        assert payload["total"] == 2
        second_workout, first_workout = payload["items"]

        # В первой тренировке два варианта жима склеены в одно упражнение.
        first_exercises = first_workout["exercises"]
        assert [exercise["name"] for exercise in first_exercises] == [
            "Жим лёжа",
            "Приседания",
            "Тяга Смита",
        ]
        bench = first_exercises[0]
        assert bench["original_name"] == "Жым лежа"
        assert bench["canonical_exercise_id"] is not None
        assert [(g["weight_kg"], g["sets"], g["reps"]) for g in bench["groups"]] == [
            (80.0, 2, 6),
            (85.0, 1, 5),
        ]
        assert first_exercises[1]["original_name"] == "Присед"
        assert first_exercises[1]["name"] == "Приседания"
        assert first_exercises[2]["original_name"] == "Тяга Смита"

        # Во второй тренировке опечатка «Тяга Смитта» привязалась к «Тяга Смита»,
        # а жим и приседания ссылаются на те же канонические упражнения.
        second_exercises = second_workout["exercises"]
        assert [exercise["name"] for exercise in second_exercises] == [
            "Жим лёжа",
            "Приседания",
            "Тяга Смита",
        ]
        assert second_exercises[0]["canonical_exercise_id"] == bench["canonical_exercise_id"]
        assert (
            second_exercises[1]["canonical_exercise_id"]
            == first_exercises[1]["canonical_exercise_id"]
        )
        assert (
            second_exercises[2]["canonical_exercise_id"]
            == first_exercises[2]["canonical_exercise_id"]
        )
        assert second_exercises[2]["original_name"] == "Тяга Смитта"


async def test_backfill_canonicalizes_legacy_rows_and_merges_duplicates() -> None:
    from datetime import date
    from decimal import Decimal

    async with SessionFactory() as session:
        user = User(
            telegram_user_id=606,
            username="legacy",
            first_name="Старые данные",
            timezone="Europe/Moscow",
        )
        session.add(user)
        await session.flush()

        workout = Workout(
            user_id=user.id,
            performed_on=date(2026, 11, 1),
            raw_text="Жым лежа 80x6\nЖим штанги лёжа 85 на 2 по 5\nПрисед 100x5x5",
            source="text",
        )
        first = Exercise(name="Жым лежа", name_key="жым лежа", position=1)
        first.set_groups.append(SetGroup(position=1, weight_kg=Decimal("80"), sets=1, reps=6))
        second = Exercise(name="Жим штанги лёжа", name_key="жим штанги лежа", position=2)
        second.set_groups.append(SetGroup(position=1, weight_kg=Decimal("85"), sets=2, reps=5))
        third = Exercise(name="Присед", name_key="присед", position=3)
        third.set_groups.append(SetGroup(position=1, weight_kg=Decimal("100"), sets=5, reps=5))
        workout.exercises.extend([first, second, third])
        session.add(workout)
        await session.commit()
        workout_id = workout.id
        user_id = user.id

    assert await backfill_exercise_canonicalization() == 3
    # Повторный запуск идемпотентен.
    assert await backfill_exercise_canonicalization() == 0

    async with SessionFactory() as session:
        canonicals = list(
            (
                await session.execute(
                    select(CanonicalExercise)
                    .where(CanonicalExercise.user_id == user_id)
                    .order_by(CanonicalExercise.name)
                )
            )
            .scalars()
            .all()
        )
        assert [item.name for item in canonicals] == ["Жим лёжа", "Приседания"]

        exercises = list(
            (
                await session.execute(
                    select(Exercise)
                    .where(Exercise.workout_id == workout_id)
                    .options(
                        selectinload(Exercise.set_groups),
                        selectinload(Exercise.canonical_exercise),
                    )
                    .order_by(Exercise.position)
                )
            )
            .scalars()
            .unique()
            .all()
        )
        assert [exercise.name for exercise in exercises] == ["Жим лёжа", "Приседания"]
        assert all(exercise.canonical_exercise_id is not None for exercise in exercises)
        assert [exercise.original_name for exercise in exercises] == ["Жым лежа", "Присед"]
        assert exercises[0].name_key == "жим лежа"
        assert exercises[1].name_key == "приседания"

        moved_groups = sorted(exercises[0].set_groups, key=lambda group: group.position)
        assert [(str(g.weight_kg), g.sets, g.reps, g.position) for g in moved_groups] == [
            ("80.00", 1, 6, 1),
            ("85.00", 2, 5, 2),
        ]
        assert [(str(g.weight_kg), g.sets, g.reps) for g in exercises[1].set_groups] == [
            ("100.00", 5, 5)
        ]

        aliases = list(
            (
                await session.execute(
                    select(ExerciseAlias).where(ExerciseAlias.user_id == user_id)
                )
            )
            .scalars()
            .all()
        )
        assert {alias.alias_key for alias in aliases} == {
            "жым лежа",
            "жим штанги лежа",
            "присед",
        }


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


async def test_markers_bodyweight_and_calendar_kinds() -> None:
    from datetime import date

    from app.message_parser import parse_message

    async def add_from_message(
        *,
        telegram_user_id: int,
        message_text: str,
        message_day: date,
        message_id: int,
        replace: bool = False,
    ) -> None:
        from app.services import save_message_workouts

        result = parse_message(message_text, today=message_day)
        assert not result.is_empty, (message_text, result.errors)
        async with SessionFactory() as session:
            user = await upsert_telegram_user(
                session,
                telegram_user_id=telegram_user_id,
                username="tester",
                first_name="Тест",
            )
            await save_message_workouts(
                session,
                user=user,
                items=[(item.parsed, item.performed_on) for item in result.workouts],
                raw_text=message_text,
                source="text",
                chat_id=777,
                message_id=message_id,
                replace_existing=replace,
            )

    await add_from_message(
        telegram_user_id=808,
        message_text="Волейбол 2 часа",
        message_day=date(2026, 12, 1),
        message_id=1,
    )
    await add_from_message(
        telegram_user_id=808,
        message_text="Зал: жим лёжа 80x6x3, подтягивания 3x10, отжимания 3x15",
        message_day=date(2026, 12, 1),
        message_id=2,
    )
    await add_from_message(
        telegram_user_id=808,
        message_text="С собственным весом: отжимания 3x15, планка 3x60",
        message_day=date(2026, 12, 2),
        message_id=3,
    )
    await add_from_message(
        telegram_user_id=808,
        message_text="Зал",
        message_day=date(2026, 12, 3),
        message_id=4,
    )
    # В один день несколько видов тренировок.
    await add_from_message(
        telegram_user_id=808,
        message_text="Вчера волейбол, сегодня зал",
        message_day=date(2026, 12, 5),
        message_id=5,
    )

    async with make_client() as client:
        payload = (await client.get("/api/workouts", params={"limit": 100})).json()
        assert payload["total"] == 6
        items = payload["items"]

        # Свежие сверху: зал 5 декабря, затем волейбол 4 декабря.
        assert items[0]["performed_on"] == "2026-12-05"
        assert items[0]["kind"] == "gym"
        assert items[1]["performed_on"] == "2026-12-04"
        assert items[1]["kind"] == "volleyball"
        assert "source_chat_id" not in items[0]  # внутренние поля не отдаём

        by_note = {(item["performed_on"], item["kind"], item["note"]): item for item in items}
        volleyball = by_note[("2026-12-01", "volleyball", "2 часа")]
        assert volleyball["kind_label"] == "Волейбол"
        assert volleyball["exercises"] == []
        assert volleyball["total_sets"] == 0
        assert volleyball["total_volume_kg"] == 0.0

        gym_marker = by_note[("2026-12-03", "gym", None)]
        assert gym_marker["exercises"] == []
        assert gym_marker["kind_label"] == "Зал"

        mixed = by_note[("2026-12-01", "gym", None)]
        assert [exercise["name"] for exercise in mixed["exercises"]] == [
            "Жим лёжа",
            "Подтягивания",
            "Отжимания",
        ]
        bench = mixed["exercises"][0]
        assert bench["groups"] == [
            {"weight_kg": 80.0, "sets": 3, "reps": 6, "volume_kg": 1440.0}
        ]
        # Упражнения с собственным весом в зале сохраняются с весом 0 кг.
        pullups = mixed["exercises"][1]
        assert pullups["groups"] == [
            {"weight_kg": 0.0, "sets": 3, "reps": 10, "volume_kg": 0.0}
        ]
        assert pullups["total_volume_kg"] == 0.0
        assert mixed["exercises"][2]["groups"][0]["weight_kg"] == 0.0
        assert mixed["total_volume_kg"] == 1440.0

        bodyweight = by_note[("2026-12-02", "bodyweight", None)]
        assert bodyweight["kind_label"] == "Свой вес"
        assert [(e["name"], e["groups"][0]["weight_kg"], e["groups"][0]["sets"], e["groups"][0]["reps"]) for e in bodyweight["exercises"]] == [
            ("Отжимания", 0.0, 3, 15),
            ("Планка", 0.0, 3, 60),
        ]
        assert bodyweight["total_volume_kg"] == 0.0

        calendar = (await client.get("/api/calendar", params={"year": 2026, "month": 12})).json()
        days = {day["date"]: day for day in calendar["days"]}
        assert days["2026-12-01"]["kinds"] == {"gym": 1, "volleyball": 1}
        assert days["2026-12-01"]["workouts"] == 2
        assert days["2026-12-01"]["volume_kg"] == 1440.0
        assert days["2026-12-02"]["kinds"] == {"bodyweight": 1}
        assert days["2026-12-03"]["kinds"] == {"gym": 1}
        assert days["2026-12-04"]["kinds"] == {"volleyball": 1}
        assert days["2026-12-05"]["kinds"] == {"gym": 1}
        assert calendar["total_workouts"] == 6
        assert calendar["kind_totals"] == {"gym": 3, "volleyball": 2, "bodyweight": 1}
        assert calendar["total_volume_kg"] == 1440.0


async def test_save_message_workouts_dedup_replace_and_undo() -> None:
    from datetime import date

    from app.message_parser import parse_message
    from app.services import (
        delete_last_workout,
        find_workouts_by_message,
        save_message_workouts,
    )

    today = date(2026, 12, 10)

    async def save_raw(text: str, *, replace: bool = False, message_id: int = 42):
        result = parse_message(text, today=today)
        async with SessionFactory() as session:
            user = await upsert_telegram_user(
                session,
                telegram_user_id=909,
                username="editor",
                first_name="Ред",
            )
            save_result = await save_message_workouts(
                session,
                user=user,
                items=[(item.parsed, item.performed_on) for item in result.workouts],
                raw_text=text,
                source="text",
                chat_id=555,
                message_id=message_id,
                replace_existing=replace,
            )
            return save_result

    first = await save_raw("Вчера волейбол, сегодня зал: жим лёжа 80x6x3")
    assert not first.duplicate
    assert [(w.kind, str(w.performed_on)) for w in first.saved] == [
        ("volleyball", "2026-12-09"),
        ("gym", "2026-12-10"),
    ]

    # Повторная доставка того же сообщения не создаёт дублей.
    duplicate = await save_raw("Вчера волейбол, сегодня зал: жим лёжа 80x6x3")
    assert duplicate.duplicate
    assert duplicate.saved == []
    assert [(w.kind, str(w.performed_on)) for w in duplicate.existing] == [
        ("volleyball", "2026-12-09"),
        ("gym", "2026-12-10"),
    ]
    async with SessionFactory() as session:
        assert len(await find_workouts_by_message(session, chat_id=555, message_id=42)) == 2

    # Редактирование сообщения заменяет тренировки этого сообщения.
    replaced = await save_raw("Зал: приседания 100x5x5", replace=True)
    assert not replaced.duplicate
    assert len(replaced.replaced) == 2
    assert [(w.kind, str(w.performed_on)) for w in replaced.saved] == [("gym", "2026-12-10")]
    assert replaced.saved[0].exercises[0].name == "Приседания"
    async with make_client() as client:
        payload = (await client.get("/api/workouts")).json()
        assert payload["total"] == 1
        assert payload["items"][0]["exercises"][0]["name"] == "Приседания"
        assert payload["items"][0]["total_volume_kg"] == 2500.0

    # Удаление последней тренировки.
    await save_raw("Волейбол 1.5 часа", message_id=43)
    async with SessionFactory() as session:
        user = await upsert_telegram_user(
            session,
            telegram_user_id=909,
            username="editor",
            first_name="Ред",
        )
        deleted = await delete_last_workout(session, user=user)
        assert deleted is not None
        assert deleted.kind == "volleyball"
        assert deleted.note == "1.5 часа"
        again = await delete_last_workout(session, user=user)
        assert again is not None and again.kind == "gym"
        nothing = await delete_last_workout(session, user=user)
        assert nothing is None
