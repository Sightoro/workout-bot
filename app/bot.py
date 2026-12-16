"""Telegram-бот «Подход»: принимает текст тренировки и сохраняет её в PostgreSQL.

Запуск: python -m app.bot (нужен BOT_TOKEN).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timezone
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramNotFound, TelegramUnauthorizedError
from aiogram.filters import Command, CommandStart
from aiogram.types import BotCommand, Message, TelegramObject

from app.config import get_settings
from app.db import SessionFactory, close_db, init_db
from app.exercise_resolver import normalize_exercise_key
from app.formatting import build_help_text, format_parse_error, format_saved_workout
from app.parser import WorkoutParseError, parse_workout
from app.services import save_workout, serialize_workout, upsert_telegram_user

logger = logging.getLogger(__name__)
router = Router(name="workout-bot")

_VOICE_TRANSCRIPT_KEYS = (
    "transcript",
    "transcription",
    "recognized_text",
    "speech_text",
    "text",
    "voice_transcript",
)


class AccessMiddleware(BaseMiddleware):
    """Личные сообщения от пользователей из белого списка (если он задан)."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, Message):
            return await handler(event, data)
        if event.chat.type != "private":
            return None
        if event.from_user is None or event.from_user.is_bot:
            return None

        settings = get_settings()
        allowed = settings.allowed_ids
        if allowed and event.from_user.id not in allowed:
            await event.answer(
                "Доступ к боту ограничен. "
                f"Ваш Telegram ID: {event.from_user.id}"
            )
            return None
        return await handler(event, data)


router.message.outer_middleware(AccessMiddleware())


def _extract_voice_transcript(message: Message) -> str | None:
    """Достаёт текст расшифровки голосового, если Telegram его прислал.

    В актуальном Bot API у Voice нет поля transcript, но модель aiogram
    сохраняет неизвестные поля в model_extra. Поэтому проверяем и voice, и
    сообщение целиком: если Telegram начнёт присылать расшифровку (или она
    уже приходит в вашем аккаунте), бот её подхватит.
    """

    containers: list[Any] = [message.voice, message]
    for container in containers:
        if container is None:
            continue
        extra = getattr(container, "model_extra", None) or {}
        for key in _VOICE_TRANSCRIPT_KEYS:
            value = extra.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                for nested_key in _VOICE_TRANSCRIPT_KEYS:
                    nested = value.get(nested_key)
                    if isinstance(nested, str) and nested.strip():
                        return nested.strip()
    return None


def _workout_date(message_date: datetime | None) -> date:
    tz = get_settings().timezone
    if message_date is None:
        return datetime.now(tz).date()
    if message_date.tzinfo is None:
        message_date = message_date.replace(tzinfo=timezone.utc)
    return message_date.astimezone(tz).date()


def _help_text() -> str:
    return build_help_text(web_url=get_settings().web_public_url.strip())


def _split_long_message(text: str, limit: int = 4000) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.split("\n"):
        if current and current_len + len(line) + 1 > limit:
            chunks.append("\n".join(current))
            current = []
            current_len = 0
        current.append(line)
        current_len += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks


async def _reply(message: Message, text: str, **kwargs: Any) -> None:
    for chunk in _split_long_message(text):
        await message.answer(chunk, **kwargs)


@router.message(CommandStart())
async def handle_start(message: Message) -> None:
    await _reply(message, _help_text(), parse_mode="HTML", disable_web_page_preview=True)


@router.message(Command("help", "помощь"))
async def handle_help(message: Message) -> None:
    await _reply(message, _help_text(), parse_mode="HTML", disable_web_page_preview=True)


@router.message(F.text.startswith("/"))
async def handle_unknown_command(message: Message) -> None:
    await message.answer("Не знаю такую команду. Доступные команды: /start и /help.")


async def _save_and_reply(
    message: Message,
    *,
    text: str,
    source: str,
    recognized_prefix: str = "",
) -> None:
    user = message.from_user
    if user is None:
        return

    prefix_block = f"{recognized_prefix}\n\n" if recognized_prefix else ""

    try:
        parsed = parse_workout(text)
    except WorkoutParseError as exc:
        await _reply(message, prefix_block + format_parse_error(exc))
        return

    performed_on = _workout_date(message.date)
    try:
        async with SessionFactory() as session:
            db_user = await upsert_telegram_user(
                session,
                telegram_user_id=user.id,
                username=user.username,
                first_name=user.first_name,
            )
            saved_workout = await save_workout(
                session,
                user=db_user,
                parsed=parsed,
                raw_text=text,
                performed_on=performed_on,
                source=source,
            )
            workout_view = serialize_workout(saved_workout)
    except Exception:
        logger.exception("Не удалось сохранить тренировку пользователя %s", user.id)
        await message.answer(
            "Не получилось сохранить тренировку из-за ошибки на сервере. "
            "Попробуйте отправить сообщение ещё раз чуть позже."
        )
        return

    settings = get_settings()
    # В ответе показываем уже канонизированные названия упражнений.
    reply = format_saved_workout(
        workout_view,
        performed_on,
        web_url=settings.web_public_url.strip(),
    )
    mappings = [
        f"«{exercise.original_name}» → «{exercise.name}»"
        for exercise in workout_view.exercises
        if exercise.original_name
        and normalize_exercise_key(exercise.original_name) != normalize_exercise_key(exercise.name)
    ]
    if mappings:
        reply += "\n\n🔎 " + "; ".join(mappings)
    if parsed.warnings:
        reply += "\n\n⚠️ " + "\n⚠️ ".join(parsed.warnings)

    logger.info(
        "Сохранена тренировка user=%s workout_date=%s exercises=%s source=%s",
        user.id,
        performed_on.isoformat(),
        len(parsed.exercises),
        source,
    )
    await _reply(message, prefix_block + reply, disable_web_page_preview=True)


@router.message(F.text)
async def handle_text(message: Message) -> None:
    await _save_and_reply(message, text=message.text or "", source="text")


@router.message(F.voice)
async def handle_voice(message: Message) -> None:
    transcript = _extract_voice_transcript(message)
    if not transcript:
        # В Bot API голосовое приходит как аудиофайл без текста. Распознавание
        # из клиента Telegram боту не передаётся, поэтому без текста сохранить
        # тренировку нельзя — просим прислать текст.
        await message.answer(
            "🎙 Голосовое получил, но Telegram не передал его текстовую расшифровку.\n\n"
            "Пришлите, пожалуйста, текст тренировки сообщением — я её разберу и сохраню."
        )
        return
    shown = transcript if len(transcript) <= 500 else transcript[:500] + "…"
    await _save_and_reply(
        message,
        text=transcript,
        source="voice",
        recognized_prefix=f"🎙 Распознано:\n«{shown}»",
    )


@router.message()
async def handle_other(message: Message) -> None:
    await message.answer(
        "Я понимаю текст и голосовые с расшифровкой. Пришлите тренировку текстом, "
        "например: «Жим лёжа 80x6x3».\nПодсказка по форматам — /help"
    )


async def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    token = settings.bot_token.strip()
    if not token:
        logger.error(
            "BOT_TOKEN не задан. Укажите токен бота в .env и выполните: docker compose up -d"
        )
        return

    # Проверяем настройки до обращения к Telegram.
    _ = settings.timezone
    _ = settings.allowed_ids

    bot = Bot(token=token)
    dispatcher = Dispatcher()
    dispatcher.include_router(router)

    @dispatcher.errors()
    async def handle_error(event: Any) -> bool:
        logger.error("Ошибка при обработке обновления: %s", event.exception, exc_info=event.exception)
        return True

    try:
        await init_db()
        me = await bot.get_me()
    except (TelegramUnauthorizedError, TelegramNotFound) as exc:
        # Неверный токен — это ошибка конфигурации: выходим с кодом 0, чтобы
        # контейнер не перезапускался бесконечно. После исправления .env нужно
        # выполнить docker compose up -d.
        logger.error("Telegram отклонил BOT_TOKEN: %s. Проверьте токен в .env.", exc)
        await bot.session.close()
        await close_db()
        return
    except TelegramAPIError as exc:
        logger.error("Не удалось авторизоваться в Telegram Bot API: %s", exc)
        await bot.session.close()
        await close_db()
        raise SystemExit(1) from exc
    except Exception:
        logger.exception("Ошибка запуска бота")
        await bot.session.close()
        await close_db()
        raise

    try:
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Начать"),
                BotCommand(command="help", description="Как записывать тренировки"),
            ]
        )
    except TelegramAPIError:
        logger.warning("Не удалось установить меню команд", exc_info=True)

    logger.info("Бот @%s запущен", me.username)
    try:
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        await bot.session.close()
        await close_db()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Бот остановлен")
