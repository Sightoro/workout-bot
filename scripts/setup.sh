#!/usr/bin/env bash
# Первый запуск «Подхода» в Docker.
#
# 1. Собирает образ и поднимает базу + веб-дневник.
# 2. Просит один раз ввести токен Telegram-бота (скрытый ввод), проверяет его
#    через getMe и сохраняет в зашифрованном виде (AES-256-GCM) в Docker-томах.
# 3. Запускает бота; при следующих запусках токен берётся из хранилища.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo "❌ Не найден docker. Установите Docker Engine и Docker Compose v2." >&2
  exit 1
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "📝 Создан .env из .env.example (при необходимости поправьте порты и настройки)."
fi

echo "🔨 Сборка образов…"
docker compose build

echo "🗄  Запуск базы и веб-дневника…"
docker compose up -d db web

echo "🔑 Ввод токена бота (ввод скрыт, токен сохранится в зашифрованном виде)…"
docker compose run --rm bot python -m app.credentials login

echo "🤖 Запуск бота…"
docker compose up -d

docker compose ps
echo
echo "Готово! Веб-дневник: http://localhost:${WEB_PORT:-8000} (порт задаётся в .env)"
echo "Логи: docker compose logs -f bot web"
