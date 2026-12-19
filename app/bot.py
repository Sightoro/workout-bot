"""Telegram-бот «Подход»: принимает тренировки и сохраняет их в PostgreSQL.

Запуск: ``python -m app.bot``.

Токен бота при первом запуске вводится интерактивно (скрытый ввод), проверяется
через Telegram и сохраняется в зашифрованном виде (см. ``app/credentials.py``).
При следующих запусках токен читается из хранилища — вводить его заново не
нужно.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime, timezone
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramNotFound, TelegramUnauthorizedError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    TelegramObject,
)

from app.config import get_settings
from app.credentials import (
    CredentialsError,
    SecretStore,
    TokenResolutionError,
    create_telegram_bot,
    install_secret_redaction,
    resolve_bot_token,
)
from app.db import SessionFactory, close_db, init_db
from app.exercise_resolver import normalize_exercise_key
from app.formatting import (
    build_help_text,
    format_saved_workout,
    format_undo_result,
    format_unknown_message,
)
from app.message_parser import parse_message
from app.schemas import WorkoutOut
from app.services import (
    delete_last_workout,
    save_message_workouts,
    serialize_workout,
    upsert_telegram_user,
)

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

# Тексты кнопок быстрого ввода. Сообщения с эмодзи тоже распознаются парсером,
# поэтому кнопки работают как обычные текстовые команды.
_QUICK_BUTTON_ROWS: tuple[tuple[str, ...], ...] = (
    ("🏐 Волейбол", "🏋️ Зал"),
    ("🤸 Свой вес", "❓ Помощь"),
)


def _main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=label) for label in row]
            for row in _QUICK_BUTTON_ROWS
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Волейбол, Зал, Свой вес или упражнения…",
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
router.edited_message.outer_middleware(AccessMiddleware())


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

    def flush() -> None:
        nonlocal current, current_len
        if current:
            chunks.append("\n".join(current))
            current = []
            current_len = 0

    for line in text.split("\n"):
        # Слишком длинную строку режем по символам, чтобы Telegram не отклонил
        # сообщение целиком (лимит Bot API — 4096 символов).
        while len(line) > limit:
            flush()
            chunks.append(line[:limit])
            line = line[limit:]
        if current and current_len + len(line) + 1 > limit:
            flush()
        current.append(line)
        current_len += len(line) + 1
    flush()
    return chunks


async def _reply(message: Message, text: str, **kwargs: Any) -> None:
    for chunk in _split_long_message(text):
        await message.answer(chunk, **kwargs)


# ---------------------------------------------------------------------------
# Короткие реплики (приветствие, спасибо, помощь, отмена)
# ---------------------------------------------------------------------------

_GREETINGS = {
    "привет", "приветик", "здравствуйте", "здравствуй", "здарова", "хай",
    "хеллоу", "hello", "hi", "ку", "доброе утро", "добрый день", "добрый вечер",
    "доброй ночи", "доброе утречко", "салют",
}
_THANKS = {
    "спасибо", "спасибки", "благодарю", "спс", "пасиб", "спасибо большое",
    "огромное спасибо", "thanks", "thank you", "благодарствую",
}
_HELP_WORDS = {
    "помощь", "помоги", "хелп", "help", "что ты умеешь", "что умеешь",
    "как пользоваться", "как записывать", "как записывать тренировки",
    "команды", "справка", "инструкция",
}
_UNDO_WORDS = {
    "отмена", "отмени", "отменить", "отмени последнее", "отмени последнюю",
    "удали последнюю", "удали последнюю тренировку", "убери последнюю",
    "убери последнюю тренировку", "удали", "убери", "undo", "откат", "назад",
}
_HOW_ARE_YOU = {"как дела", "как ты", "как настроение", "как сам", "как сама"}


def _normalize_utterance(text: str) -> str:
    value = text.lower().replace("ё", "е")
    value = re.sub(r"[^a-zа-я0-9\s]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def detect_smalltalk(text: str | None) -> str | None:
    """Распознаёт короткие реплики вне тренировок (только точное совпадение)."""

    if not text or text.lstrip().startswith("/"):
        return None
    normalized = _normalize_utterance(text)
    if normalized in _GREETINGS:
        return "greeting"
    if normalized in _THANKS:
        return "thanks"
    if normalized in _HELP_WORDS:
        return "help"
    if normalized in _UNDO_WORDS:
        return "undo"
    if normalized in _HOW_ARE_YOU:
        return "how_are_you"
    return None


def _greeting_reply() -> str:
    return (
        "Привет! 👋 Я «Подход» — дневник тренировок.\n\n"
        "Отмечай тренировку одним словом или кнопкой ниже: «Волейбол», «Зал», "
        "«С собственным весом». А можешь прислать упражнения: «Жим лёжа 80x6x3».\n\n"
        "Подробнее — /help"
    )


# ---------------------------------------------------------------------------
# Команды
# ---------------------------------------------------------------------------


@router.message(CommandStart())
async def handle_start(message: Message) -> None:
    await _reply(
        message,
        _help_text(),
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=_main_keyboard(),
    )


@router.message(Command("help", "helpme"))
async def handle_help(message: Message) -> None:
    await _reply(
        message,
        _help_text(),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


def _command_text(prefix: str, args: str | None) -> str:
    args = (args or "").strip()
    return f"{prefix} {args}".strip() if args else prefix


@router.message(Command("volleyball", "volley"))
async def handle_volleyball_command(message: Message, command: CommandObject) -> None:
    await _process_incoming_text(
        message,
        text=_command_text("Волейбол", command.args),
        raw_text=message.text or "Волейбол",
        source="command",
    )


@router.message(Command("gym", "zal"))
async def handle_gym_command(message: Message, command: CommandObject) -> None:
    await _process_incoming_text(
        message,
        text=_command_text("Зал", command.args),
        raw_text=message.text or "Зал",
        source="command",
    )


@router.message(Command("bodyweight", "bw", "street"))
async def handle_bodyweight_command(message: Message, command: CommandObject) -> None:
    await _process_incoming_text(
        message,
        text=_command_text("С собственным весом", command.args),
        raw_text=message.text or "С собственным весом",
        source="command",
    )


async def _undo_and_reply(message: Message) -> None:
    user = message.from_user
    if user is None:
        return
    try:
        async with SessionFactory() as session:
            db_user = await upsert_telegram_user(
                session,
                telegram_user_id=user.id,
                username=user.username,
                first_name=user.first_name,
            )
            deleted = await delete_last_workout(session, user=db_user)
            view = serialize_workout(deleted) if deleted is not None else None
    except Exception:
        logger.exception("Не удалось отменить тренировку пользователя %s", user.id)
        await message.answer(
            "Не получилось удалить тренировку из-за ошибки на сервере. Попробуйте ещё раз чуть позже."
        )
        return

    if view is None:
        await message.answer("🤷 Отменять нечего — в дневнике пока нет тренировок.")
        return
    await message.answer(
        format_undo_result(
            view.kind,
            view.performed_on,
            has_exercises=bool(view.exercises),
            note=view.note,
        )
    )


@router.message(Command("undo", "cancel", "otmena"))
async def handle_undo_command(message: Message) -> None:
    await _undo_and_reply(message)


@router.message(F.text.startswith("/"))
async def handle_unknown_command(message: Message) -> None:
    # Иногда тренировку по привычке начинают со слэша: «/Жим лёжа 80x6x3»
    # или «/волейбол». Если после удаления слэша это похоже на тренировку —
    # обрабатываем как обычный текст, а не отвечаем «не знаю такую команду».
    raw = (message.text or "").lstrip("/").strip()
    if raw:
        # Явные команды с латинским именем и аргументами не перехватываем:
        # «/foo 80x6» — скорее неизвестная команда, чем тренировка.
        first_word = raw.split(maxsplit=1)[0]
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,30}", first_word):
            preview = parse_message(raw, today=_workout_date(message.date))
            if not preview.is_empty:
                await _process_incoming_text(
                    message,
                    text=raw,
                    raw_text=message.text or raw,
                    source="text",
                )
                return
    await _reply(
        message,
        "Не знаю такую команду. 🤔\n\n"
        "Доступные команды: /start, /help, /volleyball, /gym, /bodyweight, /undo.\n"
        "А тренировку просто напишите текстом без слэша: «Волейбол», «Зал» или «Жим лёжа 80x6x3».",
        reply_markup=_main_keyboard(),
    )


# ---------------------------------------------------------------------------
# Основная обработка текста тренировки
# ---------------------------------------------------------------------------


def _format_views(
    views: list[WorkoutOut],
    *,
    web_url: str,
    header: str | None = None,
) -> str:
    # Ссылку на дневник добавляем только к последней тренировке из сообщения,
    # чтобы не повторять её несколько раз подряд.
    last_index = len(views) - 1
    return "\n\n".join(
        format_saved_workout(
            view,
            view.performed_on,
            web_url=web_url if index == last_index else "",
            header=header,
        )
        for index, view in enumerate(views)
    )


def _mapping_notes(views: list[WorkoutOut]) -> list[str]:
    notes: list[str] = []
    seen: set[tuple[str, str]] = set()
    for view in views:
        for exercise in view.exercises:
            if not exercise.original_name:
                continue
            if normalize_exercise_key(exercise.original_name) == normalize_exercise_key(
                exercise.name
            ):
                continue
            key = (exercise.original_name, exercise.name)
            if key in seen:
                continue
            seen.add(key)
            notes.append(f"«{exercise.original_name}» → «{exercise.name}»")
    return notes


async def _process_incoming_text(
    message: Message,
    *,
    text: str,
    raw_text: str | None = None,
    source: str = "text",
    replace_existing: bool = False,
    recognized_prefix: str = "",
) -> None:
    user = message.from_user
    if user is None:
        return
    settings = get_settings()
    raw_text = raw_text if raw_text is not None else text
    prefix_block = f"{recognized_prefix}\n\n" if recognized_prefix else ""

    # Короткие реплики понимаем только для обычных текстовых сообщений,
    # чтобы не перехватывать команды и подписи.
    if source == "text" and raw_text == text:
        intent = detect_smalltalk(text)
        if intent == "greeting":
            await _reply(message, _greeting_reply(), reply_markup=_main_keyboard())
            return
        if intent == "how_are_you":
            await _reply(
                message,
                "Всё отлично — веду дневник и жду тренировок! 💪\n"
                "Отметь «Волейбол», «Зал» или «С собственным весом».",
                reply_markup=_main_keyboard(),
            )
            return
        if intent == "thanks":
            await _reply(
                message,
                "Пожалуйста! 💪 Если что — просто напиши «Волейбол», «Зал» "
                "или пришли упражнения.",
            )
            return
        if intent == "help":
            await _reply(
                message,
                _help_text(),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            return
        if intent == "undo":
            await _undo_and_reply(message)
            return

    today = _workout_date(message.date)
    result = parse_message(text, today=today)

    if result.is_empty:
        if replace_existing:
            hint = (
                "✏️ Исправление не распознано как тренировка — "
                "оставил предыдущую версию без изменений.\n\n"
            )
        else:
            hint = ""
        await _reply(
            message,
            prefix_block + hint + format_unknown_message(result.errors),
            reply_markup=_main_keyboard(),
        )
        return

    chat_id = message.chat.id if message.chat is not None else None
    message_id = message.message_id
    try:
        async with SessionFactory() as session:
            db_user = await upsert_telegram_user(
                session,
                telegram_user_id=user.id,
                username=user.username,
                first_name=user.first_name,
            )
            save_result = await save_message_workouts(
                session,
                user=db_user,
                items=[(item.parsed, item.performed_on) for item in result.workouts],
                raw_text=raw_text,
                source=source,
                chat_id=chat_id,
                message_id=message_id,
                replace_existing=replace_existing,
            )
            source_workouts = (
                save_result.existing if save_result.duplicate else save_result.saved
            )
            views = [serialize_workout(workout) for workout in source_workouts]
    except Exception:
        logger.exception("Не удалось сохранить тренировку пользователя %s", user.id)
        await message.answer(
            "Не получилось сохранить тренировку из-за ошибки на сервере. "
            "Попробуйте отправить сообщение ещё раз чуть позже."
        )
        return

    web_url = settings.web_public_url.strip()
    if save_result.duplicate:
        reply = (
            "ℹ️ Это сообщение уже обработано — дубль не создан.\n\n"
            + _format_views(views, web_url=web_url)
        )
        await _reply(message, prefix_block + reply, reply_markup=_main_keyboard())
        return

    header = None
    if replace_existing and save_result.replaced:
        header = "✏️ Тренировка обновлена"
    reply = _format_views(views, web_url=web_url, header=header)

    mappings = _mapping_notes(views)
    if mappings:
        reply += "\n\n🔎 " + "; ".join(mappings)
    if result.warnings:
        reply += "\n\n⚠️ " + "\n⚠️ ".join(result.warnings)
    if result.errors:
        reply += "\n\n⚠️ Не удалось разобрать часть сообщения:\n• " + "\n• ".join(
            result.errors
        )

    logger.info(
        "Сохранено тренировок: %s, user=%s dates=%s kinds=%s source=%s edit=%s",
        len(views),
        user.id,
        ",".join(sorted({view.performed_on.isoformat() for view in views})),
        ",".join(view.kind for view in views),
        source,
        replace_existing,
    )
    await _reply(
        message,
        prefix_block + reply,
        disable_web_page_preview=True,
        reply_markup=_main_keyboard(),
    )


@router.message(F.text)
async def handle_text(message: Message) -> None:
    await _process_incoming_text(
        message,
        text=message.text or "",
        source="text",
    )


@router.message(F.caption)
async def handle_caption(message: Message) -> None:
    # Подпись к фото/видео/документу обрабатываем как обычный текст:
    # «фото зала + подпись "Зал: жим 80x6x3"» тоже сохранится.
    await _process_incoming_text(
        message,
        text=message.caption or "",
        source="caption",
    )


@router.message(F.voice)
async def handle_voice(message: Message) -> None:
    transcript = _extract_voice_transcript(message)
    if not transcript:
        # В Bot API голосовое приходит как аудиофайл без текста. Распознавание
        # из клиента Telegram боту не передаётся, поэтому без текста сохранить
        # тренировку нельзя — просим прислать текст.
        await message.answer(
            "🎙 Голосовое получил, но Telegram не передал его текстовую расшифровку.\n\n"
            "Пришлите, пожалуйста, текст тренировки сообщением — я её разберу и сохраню. "
            "Например: «Волейбол» или «Жим лёжа 80x6x3»."
        )
        return
    shown = transcript if len(transcript) <= 500 else transcript[:500] + "…"
    await _process_incoming_text(
        message,
        text=transcript,
        source="voice",
        recognized_prefix=f"🎙 Распознано:\n«{shown}»",
    )


@router.message()
async def handle_other(message: Message) -> None:
    await _reply(
        message,
        "Я понимаю текст, подписи к фото/видео и голосовые с расшифровкой. "
        "Пришлите тренировку текстом, например: «Волейбол», «Зал» или «Жим лёжа 80x6x3».\n"
        "Подсказка по форматам — /help",
        reply_markup=_main_keyboard(),
    )


# ---------------------------------------------------------------------------
# Редактирование сообщений: исправил сообщение — тренировка обновилась
# ---------------------------------------------------------------------------


@router.edited_message(F.text)
async def handle_edited_text(message: Message) -> None:
    await _process_incoming_text(
        message,
        text=message.text or "",
        source="text",
        replace_existing=True,
    )


@router.edited_message(F.caption)
async def handle_edited_caption(message: Message) -> None:
    await _process_incoming_text(
        message,
        text=message.caption or "",
        source="caption",
        replace_existing=True,
    )


# ---------------------------------------------------------------------------
# Запуск
# ---------------------------------------------------------------------------

_BOT_COMMANDS = [
    BotCommand(command="start", description="Начать"),
    BotCommand(command="help", description="Как записывать тренировки"),
    BotCommand(command="volleyball", description="Отметить волейбол"),
    BotCommand(command="gym", description="Отметить зал или записать упражнения"),
    BotCommand(command="bodyweight", description="Тренировка с собственным весом"),
    BotCommand(command="undo", description="Удалить последнюю тренировку"),
]


async def _resolve_token(settings: Any) -> str | None:
    """Достаёт токен из зашифрованного хранилища или вводит его при первом старте."""

    try:
        store = SecretStore.from_settings(settings)
        resolution = await resolve_bot_token(
            store,
            env_token=settings.bot_token,
            api_base_url=settings.telegram_api_base_url.strip(),
        )
    except (TokenResolutionError, CredentialsError, OSError) as exc:
        logger.error("%s", exc)
        return None
    if resolution.source != "store":
        logger.info("Токен бота получен из источника: %s", resolution.source)
    if resolution.username:
        logger.info("Бот: @%s", resolution.username)
    return resolution.token


async def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    # Проверяем настройки до обращения к Telegram.
    _ = settings.timezone
    _ = settings.allowed_ids

    token = await _resolve_token(settings)
    if not token:
        # Ошибка конфигурации: выходим без бесконечного перезапуска контейнера.
        return
    install_secret_redaction(token)

    bot = create_telegram_bot(token, api_base_url=settings.telegram_api_base_url.strip())
    dispatcher = Dispatcher()
    dispatcher.include_router(router)

    @dispatcher.errors()
    async def handle_error(event: Any) -> bool:
        logger.error(
            "Ошибка при обработке обновления: %s",
            event.exception,
            exc_info=event.exception,
        )
        return True

    try:
        await init_db()
        me = await bot.get_me()
    except (TelegramUnauthorizedError, TelegramNotFound) as exc:
        # Неверный или отозванный токен — ошибка конфигурации: выходим с кодом 0,
        # чтобы контейнер не перезапускался бесконечно. Токен нужно ввести заново.
        logger.error(
            "Telegram отклонил токен бота: %s. Введите токен заново: "
            "python -m app.credentials login (или docker compose run --rm bot "
            "python -m app.credentials login).",
            exc,
        )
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
        await bot.set_my_commands(_BOT_COMMANDS)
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
