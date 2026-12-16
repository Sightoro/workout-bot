"""Общая настройка тестов.

Интеграционные тесты API запускаются только если задана отдельная тестовая
база: TEST_DATABASE_URL=postgresql+asyncpg://workout:workout@localhost:5432/workout_test

Переменные окружения выставляются до первого импорта app.config / app.db,
поэтому локальный .env пользователя не влияет на результаты тестов.
"""

import os

# Детерминированные настройки для unit-тестов (env имеет приоритет над .env).
os.environ["APP_TIMEZONE"] = "Europe/Moscow"
os.environ["BOT_TOKEN"] = ""
os.environ["ALLOWED_TELEGRAM_USER_IDS"] = ""
os.environ["WEB_TELEGRAM_USER_ID"] = ""
os.environ["WEB_PUBLIC_URL"] = ""

_TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()
if _TEST_DATABASE_URL:
    os.environ["DATABASE_URL"] = _TEST_DATABASE_URL
