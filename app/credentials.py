"""Зашифрованное хранилище кредов (токен Telegram-бота) и работа с ним.

Как это устроено
----------------
* Токен шифруется AES-256-GCM (библиотека ``cryptography``) со случайным
  96-битным nonce на каждое сохранение. В файл попадает только шифртекст и
  метаданные; открытый токен на диск не пишется и не логируется.
* Мастер-ключ (32 байта) хранится отдельно от шифртекста:
    - переменная окружения ``CREDENTIALS_MASTER_KEY`` (base64/hex) — лучший
      вариант для продакшена: ключ живёт в секрет-менеджере/Docker secrets и
      не попадает на диск рядом с шифртекстом;
    - либо файл ``CREDENTIALS_KEY_FILE`` с правами 0600 (создаётся
      автоматически при первом запуске, если ключ не задан).
* Файл секрета создаётся атомарно (временный файл 0600 + ``os.replace``),
  каталоги — с правами 0700.
* AAD (associated data) привязан к имени секрета и версии формата: шифртекст
  нельзя безнаказанно переставить между разными секретами.
* Первый ввод токена: интерактивный скрытый ввод (``getpass``) при запуске
  бота или командой ``python -m app.credentials login``. Перед сохранением
  токен проверяется через Telegram ``getMe``. При следующих запусках токен
  читается из хранилища и заново вводить его не нужно.
* Переменная ``BOT_TOKEN`` поддерживается только как источник для миграции:
  если токен найден в окружении, он проверяется, шифруется и сохраняется в
  хранилище (после этого переменную можно убрать из ``.env``).

CLI::

    python -m app.credentials login       # ввести токен (скрыто), проверить, сохранить
    python -m app.credentials status      # показать состояние хранилища (без токена)
    python -m app.credentials logout      # удалить сохранённый токен
    python -m app.credentials rotate-key  # перешифровать секреты новым ключом
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import getpass
import json
import logging
import os
import re
import secrets
import sys
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

BOT_TOKEN_SECRET = "bot_token"
ENVELOPE_VERSION = 1
ALGORITHM = "AES-256-GCM"
_NONCE_BYTES = 12
_KEY_BYTES = 32
_SECRET_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_BOT_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{20,}$")


class CredentialsError(RuntimeError):
    """Ошибка хранилища кредов (ключ, формат файла, расшифровка)."""


class TokenFormatError(CredentialsError):
    """Токен не похож на токен Telegram-бота."""


class TokenRejectedError(CredentialsError):
    """Telegram отклонил токен (Unauthorized / NotFound)."""


class TokenVerificationError(CredentialsError):
    """Не удалось проверить токен через Telegram (сеть/API)."""


class TokenResolutionError(CredentialsError):
    """Не удалось получить токен бота ни из хранилища, ни интерактивно."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def default_credentials_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME", "").strip()
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "podhod" / "credentials"


def default_key_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / "podhod" / "master.key"


def parse_master_key(raw: str) -> bytes:
    """Разбирает мастер-ключ из base64 (urlsafe/обычный) или hex (64 символа)."""

    value = (raw or "").strip()
    if not value:
        raise CredentialsError("Мастер-ключ пустой.")
    if re.fullmatch(r"[0-9a-fA-F]{64}", value):
        return bytes.fromhex(value)
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            padded = value + "=" * (-len(value) % 4)
            key = decoder(padded)
        except (binascii.Error, ValueError):
            continue
        if len(key) == _KEY_BYTES:
            return key
    raise CredentialsError(
        "Мастер-ключ должен быть 32 байтами в base64 (44 символа) или 64 hex-символами."
    )


def normalize_bot_token(raw: str) -> str:
    """Проверяет формат токена, не раскрывая его в тексте ошибок."""

    token = (raw or "").strip()
    if not token:
        raise TokenFormatError("Токен пустой.")
    if any(char.isspace() for char in token):
        raise TokenFormatError(
            "Токен не должен содержать пробелов. Скопируйте его целиком из @BotFather."
        )
    if not _BOT_TOKEN_RE.match(token):
        raise TokenFormatError(
            "Токен должен быть в формате «123456789:AA…» (получить можно у @BotFather)."
        )
    return token


def mask_token(token: str) -> str:
    """Безопасное представление токена для вывода: только id бота."""

    token = (token or "").strip()
    if ":" in token:
        bot_id = token.split(":", 1)[0]
        return f"{bot_id}:••••••••"
    return "••••••••"


def _atomic_write_private(path: Path, data: bytes) -> None:
    """Пишет файл атомарно с правами 0600 (временный файл + os.replace)."""

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:  # pragma: no cover - экзотические ФС
        pass


@dataclass
class SecretStatus:
    name: str
    exists: bool
    path: Path
    saved_at: str | None = None
    key_source: str = ""
    valid: bool = False
    error: str | None = None


class SecretStore:
    """Файловое хранилище секретов, зашифрованных AES-256-GCM."""

    def __init__(
        self,
        *,
        directory: Path,
        key_file: Path,
        master_key: str | None = None,
    ) -> None:
        self.directory = Path(directory).expanduser()
        self.key_file = Path(key_file).expanduser()
        self._env_master_key_raw = (master_key or "").strip() or None
        self._env_key: bytes | None = None
        if self._env_master_key_raw is not None:
            self._env_key = parse_master_key(self._env_master_key_raw)
        self._cached_file_key: bytes | None = None

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> SecretStore:
        settings = settings or get_settings()
        directory_raw = settings.credentials_dir.strip()
        key_file_raw = settings.credentials_key_file.strip()
        return cls(
            directory=Path(directory_raw).expanduser() if directory_raw else default_credentials_dir(),
            key_file=Path(key_file_raw).expanduser() if key_file_raw else default_key_file(),
            master_key=settings.credentials_master_key or None,
        )

    # ------------------------------------------------------------------ keys
    @property
    def uses_env_key(self) -> bool:
        return self._env_key is not None

    def key_source(self) -> str:
        if self.uses_env_key:
            return "env:CREDENTIALS_MASTER_KEY"
        return f"file:{self.key_file}"

    def _load_or_create_key(self) -> bytes:
        if self._env_key is not None:
            return self._env_key
        if self._cached_file_key is not None:
            return self._cached_file_key
        if self.key_file.exists():
            try:
                raw = self.key_file.read_text(encoding="utf-8")
            except OSError as exc:
                raise CredentialsError(f"Не удалось прочитать файл мастер-ключа: {exc}") from exc
            key = parse_master_key(raw)
            self._cached_file_key = key
            return key

        _ensure_private_dir(self.key_file.parent)
        key = secrets.token_bytes(_KEY_BYTES)
        encoded = base64.urlsafe_b64encode(key).decode("ascii") + "\n"
        try:
            fd = os.open(self.key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # Параллельный запуск уже создал ключ — читаем его.
            return self._load_or_create_key()
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            try:
                os.unlink(self.key_file)
            except OSError:
                pass
            raise
        self._cached_file_key = key
        return key

    # --------------------------------------------------------------- secrets
    def _secret_path(self, name: str) -> Path:
        if not _SECRET_NAME_RE.match(name):
            raise CredentialsError(f"Недопустимое имя секрета: {name!r}")
        return self.directory / f"{name}.enc"

    @staticmethod
    def _aad(name: str) -> bytes:
        return f"podhod:{name}:v{ENVELOPE_VERSION}".encode("utf-8")

    def _encrypt_envelope(self, name: str, value: str, key: bytes) -> dict[str, Any]:
        nonce = secrets.token_bytes(_NONCE_BYTES)
        ciphertext = AESGCM(key).encrypt(
            nonce,
            value.encode("utf-8"),
            self._aad(name),
        )
        return {
            "version": ENVELOPE_VERSION,
            "algorithm": ALGORITHM,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
            "saved_at": _now_iso(),
        }

    def save(self, name: str, value: str) -> Path:
        path = self._secret_path(name)
        _ensure_private_dir(self.directory)
        key = self._load_or_create_key()
        envelope = self._encrypt_envelope(name, value, key)
        payload = json.dumps(envelope, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
        _atomic_write_private(path, payload)
        return path

    def load(self, name: str) -> str | None:
        path = self._secret_path(name)
        if not path.exists():
            return None
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CredentialsError(f"Файл секрета {path} повреждён: {exc}") from exc
        if not isinstance(envelope, dict):
            raise CredentialsError(f"Файл секрета {path} имеет неверный формат.")
        if envelope.get("version") != ENVELOPE_VERSION or envelope.get("algorithm") != ALGORITHM:
            raise CredentialsError(f"Неподдерживаемая версия или алгоритм шифрования в {path}.")
        try:
            nonce = base64.b64decode(str(envelope["nonce"]), validate=True)
            ciphertext = base64.b64decode(str(envelope["ciphertext"]), validate=True)
        except (KeyError, binascii.Error, ValueError) as exc:
            raise CredentialsError(f"Файл секрета {path} повреждён: {exc}") from exc
        if len(nonce) != _NONCE_BYTES:
            raise CredentialsError(f"Файл секрета {path} повреждён: неверная длина nonce.")
        key = self._load_or_create_key()
        try:
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, self._aad(name))
        except InvalidTag as exc:
            raise CredentialsError(
                "Не удалось расшифровать сохранённый секрет: неверный мастер-ключ "
                "или файл повреждён. Введите токен заново командой "
                "`python -m app.credentials login`."
            ) from exc
        return plaintext.decode("utf-8")

    def delete(self, name: str) -> bool:
        path = self._secret_path(name)
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False

    def status(self, name: str) -> SecretStatus:
        path = self._secret_path(name)
        status = SecretStatus(
            name=name,
            exists=path.exists(),
            path=path,
            key_source=self.key_source(),
        )
        if not path.exists():
            return status
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(envelope, dict) and isinstance(envelope.get("saved_at"), str):
                status.saved_at = envelope["saved_at"]
        except (OSError, ValueError):
            pass
        try:
            value = self.load(name)
            status.valid = value is not None
        except CredentialsError as exc:
            status.error = str(exc)
        return status

    def rotate_key(self) -> list[str]:
        """Перешифровывает все секреты новым файловым мастер-ключом.

        Требует, чтобы ключ хранился в файле (не в CREDENTIALS_MASTER_KEY).
        Старые файлы заменяются атомарно; при ошибке до замены ключа
        исходные данные не меняются.
        """

        if self.uses_env_key:
            raise CredentialsError(
                "Мастер-ключ задан через CREDENTIALS_MASTER_KEY: ротация выполняется "
                "средствами вашего секрет-хранилища (обновите переменную окружения)."
            )
        old_key = self._load_or_create_key()
        secret_names = sorted(
            path.name[: -len(".enc")]
            for path in self.directory.glob("*.enc")
            if path.is_file()
        )
        # Расшифровываем всё старым ключом до любых изменений на диске.
        decrypted: dict[str, str] = {}
        for name in secret_names:
            path = self.directory / f"{name}.enc"
            envelope = json.loads(path.read_text(encoding="utf-8"))
            try:
                nonce = base64.b64decode(str(envelope["nonce"]), validate=True)
                ciphertext = base64.b64decode(str(envelope["ciphertext"]), validate=True)
                plaintext = AESGCM(old_key).decrypt(nonce, ciphertext, self._aad(name))
            except (InvalidTag, KeyError, ValueError, binascii.Error) as exc:
                raise CredentialsError(
                    f"Секрет {name} не расшифровывается текущим ключом — ротация отменена."
                ) from exc
            decrypted[name] = plaintext.decode("utf-8")

        new_key = secrets.token_bytes(_KEY_BYTES)
        _ensure_private_dir(self.key_file.parent)
        _ensure_private_dir(self.directory)
        # Сначала готовим новые шифртексты во временных файлах.
        temp_replacements: list[tuple[Path, Path]] = []
        key_tmp = self.key_file.parent / f".{self.key_file.name}.{secrets.token_hex(8)}.tmp"
        try:
            for name, value in decrypted.items():
                envelope = self._encrypt_envelope(name, value, new_key)
                payload = (
                    json.dumps(envelope, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
                )
                target = self.directory / f"{name}.enc"
                tmp = self.directory / f".{name}.enc.{secrets.token_hex(8)}.tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                temp_replacements.append((tmp, target))
            encoded_key = base64.urlsafe_b64encode(new_key).decode("ascii") + "\n"
            fd = os.open(key_tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded_key)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(key_tmp, self.key_file)
            os.chmod(self.key_file, 0o600)
            for tmp, target in temp_replacements:
                os.replace(tmp, target)
                os.chmod(target, 0o600)
        except BaseException:
            for tmp, _target in temp_replacements:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            try:
                os.unlink(key_tmp)
            except OSError:
                pass
            raise
        self._cached_file_key = new_key
        return list(decrypted)


# ---------------------------------------------------------------------------
# Токен бота: сохранение, проверка, разрешение при старте
# ---------------------------------------------------------------------------


def save_bot_token(store: SecretStore, raw_token: str) -> str:
    token = normalize_bot_token(raw_token)
    store.save(BOT_TOKEN_SECRET, token)
    return token


def load_bot_token(store: SecretStore) -> str | None:
    value = store.load(BOT_TOKEN_SECRET)
    if value is None:
        return None
    try:
        return normalize_bot_token(value)
    except TokenFormatError as exc:
        raise CredentialsError(
            "Сохранённый токен повреждён или имеет неверный формат. "
            "Введите токен заново: python -m app.credentials login"
        ) from exc


def create_telegram_bot(token: str, *, api_base_url: str = "") -> Any:
    """Создаёт aiogram.Bot (с опциональным своим Bot API сервером)."""

    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.client.telegram import TelegramAPIServer

    base = (api_base_url or "").strip()
    if base:
        session = AiohttpSession(api=TelegramAPIServer.from_base(base))
        return Bot(token=token, session=session)
    return Bot(token=token)


async def verify_bot_token(token: str, *, api_base_url: str = "") -> tuple[int, str | None]:
    """Проверяет токен через Telegram getMe; возвращает (id бота, username)."""

    from aiogram.exceptions import (
        TelegramAPIError,
        TelegramNotFound,
        TelegramUnauthorizedError,
    )

    bot = create_telegram_bot(token, api_base_url=api_base_url)
    try:
        me = await bot.get_me()
        return int(me.id), me.username
    except (TelegramUnauthorizedError, TelegramNotFound) as exc:
        raise TokenRejectedError(
            "Telegram отклонил токен (неверный или отозванный). "
            "Проверьте токен в @BotFather и попробуйте снова."
        ) from exc
    except TelegramAPIError as exc:
        raise TokenVerificationError(
            f"Не удалось проверить токен через Telegram: {exc}"
        ) from exc
    except Exception as exc:  # сетевые ошибки aiohttp и т.п.
        raise TokenVerificationError(
            f"Не удалось связаться с Telegram для проверки токена: {exc}"
        ) from exc
    finally:
        try:
            await bot.session.close()
        except Exception:  # pragma: no cover
            pass


@dataclass
class BotTokenResolution:
    token: str
    source: str  # "store" | "env" | "prompt"
    bot_id: int | None = None
    username: str | None = None


VerifyFn = Callable[[str], Awaitable[tuple[int, str | None]]]
PromptFn = Callable[[str], str]
EchoFn = Callable[[str], None]


async def resolve_bot_token(
    store: SecretStore,
    *,
    env_token: str = "",
    api_base_url: str = "",
    interactive: bool | None = None,
    verify: VerifyFn | None = None,
    prompt: PromptFn | None = None,
    echo: EchoFn | None = None,
    max_attempts: int = 3,
) -> BotTokenResolution:
    """Возвращает рабочий токен бота, при необходимости сохраняя его.

    1. Читает зашифрованный токен из хранилища — его не нужно вводить заново.
    2. Если в хранилище пусто, а в окружении есть BOT_TOKEN (legacy) — проверяет,
       шифрует и сохраняет его.
    3. Если токена нет и запуск интерактивный — предлагает ввести его скрыто,
       проверяет через getMe и сохраняет в зашифрованном виде.
    """

    echo = echo or (lambda message: print(message))
    if interactive is None:
        interactive = bool(getattr(sys.stdin, "isatty", lambda: False)())
    if prompt is None:
        prompt = getpass.getpass
    if verify is None:
        async def verify(token: str) -> tuple[int, str | None]:
            return await verify_bot_token(token, api_base_url=api_base_url)

    stored_error: CredentialsError | None = None
    try:
        stored = load_bot_token(store)
    except CredentialsError as exc:
        stored = None
        stored_error = exc
    if stored:
        return BotTokenResolution(token=stored, source="store")

    env_raw = (env_token or "").strip()
    if env_raw:
        try:
            token = normalize_bot_token(env_raw)
            bot_id, username = await verify(token)
            save_bot_token(store, token)
            echo(
                "🔐 Токен из BOT_TOKEN проверен и сохранён в зашифрованном виде "
                f"({store.key_source()}). Переменную BOT_TOKEN можно убрать из .env."
            )
            return BotTokenResolution(
                token=token, source="env", bot_id=bot_id, username=username
            )
        except TokenRejectedError as exc:
            raise TokenResolutionError(
                f"BOT_TOKEN из окружения отклонён Telegram: {exc} "
                "Уберите неверный BOT_TOKEN из .env и введите токен заново."
            ) from exc
        except TokenFormatError as exc:
            raise TokenResolutionError(
                f"BOT_TOKEN из окружения имеет неверный формат: {exc}"
            ) from exc
        except TokenVerificationError as exc:
            raise TokenResolutionError(str(exc)) from exc

    if not interactive:
        message = (
            "🔑 Токен бота не найден в зашифрованном хранилище.\n"
            "Введите его один раз в терминале (ввод скрыт):\n"
            "  python -m app.credentials login\n"
            "или в Docker:\n"
            "  docker compose run --rm bot python -m app.credentials login\n"
            "После этого токен сохранится в зашифрованном виде, и `docker compose up -d` "
            "запустит бота без повторного ввода."
        )
        if stored_error is not None:
            message = f"{stored_error}\n\n{message}"
        raise TokenResolutionError(message)

    echo("🔑 Токен бота ещё не сохранён. Введите его один раз — ввод скрыт.")
    if stored_error is not None:
        echo(f"⚠️ {stored_error}")
    last_error: str | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            raw = prompt("Токен Telegram-бота (от @BotFather): ")
        except (EOFError, KeyboardInterrupt) as exc:
            raise TokenResolutionError("Ввод токена прерван.") from exc
        try:
            token = normalize_bot_token(raw)
        except TokenFormatError as exc:
            last_error = str(exc)
            echo(f"❌ {last_error}")
            continue
        try:
            bot_id, username = await verify(token)
        except TokenRejectedError as exc:
            last_error = str(exc)
            echo(f"❌ {last_error}")
            continue
        except TokenVerificationError as exc:
            # Проблема сети — повторять ввод токена смысла нет.
            raise TokenResolutionError(str(exc)) from exc
        path = store.save(BOT_TOKEN_SECRET, token)
        who = f"@{username}" if username else f"id {bot_id}"
        echo(
            f"✅ Токен проверен ({who}) и сохранён в зашифрованном виде: {path} "
            f"(ключ: {store.key_source()})."
        )
        return BotTokenResolution(
            token=token, source="prompt", bot_id=bot_id, username=username
        )
    raise TokenResolutionError(
        "Не удалось получить корректный токен. "
        f"Последняя ошибка: {last_error or 'неизвестно'}"
    )


class SecretRedactionFilter(logging.Filter):
    """Вырезает известные секреты из сообщений логов."""

    def __init__(self, secrets_to_hide: Iterable[str]) -> None:
        super().__init__()
        self._secrets = [item for item in secrets_to_hide if item and len(item) >= 8]

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover
            return True
        redacted = message
        for secret in self._secrets:
            redacted = redacted.replace(secret, "<redacted>")
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def install_secret_redaction(*secret_values: str) -> None:
    """Вешает фильтр редактирования секретов на все обработчики root-логгера."""

    root = logging.getLogger()
    secret_filter = SecretRedactionFilter(secret_values)
    for handler in root.handlers:
        handler.addFilter(secret_filter)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _cli_login(store: SecretStore, settings: Settings) -> int:
    echo = print
    try:
        token_raw = getpass.getpass("Токен Telegram-бота (ввод скрыт): ")
    except (EOFError, KeyboardInterrupt):
        echo("Ввод прерван.")
        return 1
    try:
        token = normalize_bot_token(token_raw)
    except TokenFormatError as exc:
        echo(f"❌ {exc}")
        return 1
    try:
        bot_id, username = asyncio.run(
            verify_bot_token(token, api_base_url=settings.telegram_api_base_url)
        )
    except TokenRejectedError as exc:
        echo(f"❌ {exc}")
        return 1
    except TokenVerificationError as exc:
        echo(f"❌ {exc}")
        echo("Токен не сохранён. Проверьте подключение к интернету и повторите.")
        return 1
    path = store.save(BOT_TOKEN_SECRET, token)
    who = f"@{username}" if username else f"id {bot_id}"
    echo(f"✅ Токен проверен ({who}) и сохранён в зашифрованном виде.")
    echo(f"   Файл: {path}")
    echo(f"   Ключ: {store.key_source()}")
    echo("   Запустить бота: docker compose up -d  (или python -m app.bot)")
    return 0


def _cli_status(store: SecretStore) -> int:
    status = store.status(BOT_TOKEN_SECRET)
    print(f"Хранилище: {store.directory}")
    print(f"Мастер-ключ: {store.key_source()}")
    if not status.exists:
        print("Токен бота: не сохранён. Введите: python -m app.credentials login")
        return 0
    masked = "—"
    if status.valid:
        try:
            value = store.load(BOT_TOKEN_SECRET)
            if value:
                masked = mask_token(value)
        except CredentialsError as exc:
            status.valid = False
            status.error = str(exc)
    if status.valid:
        print(f"Токен бота: сохранён и расшифровывается ({masked})")
        if status.saved_at:
            print(f"   Сохранён: {status.saved_at}")
        return 0
    print(f"Токен бота: файл есть, но не расшифровывается: {status.error}")
    return 1


def _cli_logout(store: SecretStore) -> int:
    if store.delete(BOT_TOKEN_SECRET):
        print("Токен бота удалён из хранилища.")
    else:
        print("Сохранённого токена нет.")
    return 0


def _cli_rotate_key(store: SecretStore) -> int:
    names = store.rotate_key()
    print(f"Мастер-ключ обновлён. Перешифровано секретов: {len(names)}.")
    print(f"Ключ: {store.key_file}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.credentials",
        description="Зашифрованное хранилище токена Telegram-бота",
    )
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("login", help="ввести токен, проверить и сохранить (скрытый ввод)")
    subparsers.add_parser("status", help="показать состояние хранилища без раскрытия токена")
    subparsers.add_parser("logout", help="удалить сохранённый токен")
    subparsers.add_parser("rotate-key", help="перешифровать секреты новым файловым ключом")
    args = parser.parse_args(argv)
    command = args.command or "status"

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    settings = get_settings()
    try:
        store = SecretStore.from_settings(settings)
    except CredentialsError as exc:
        print(f"❌ {exc}")
        return 1

    if command == "login":
        return _cli_login(store, settings)
    if command == "status":
        return _cli_status(store)
    if command == "logout":
        return _cli_logout(store)
    if command == "rotate-key":
        try:
            return _cli_rotate_key(store)
        except CredentialsError as exc:
            print(f"❌ {exc}")
            return 1
    parser.print_help()
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
