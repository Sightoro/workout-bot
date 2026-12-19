from __future__ import annotations

from functools import lru_cache
from urllib.parse import quote, quote_plus
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Telegram
    # BOT_TOKEN не обязателен: токен вводится при первом запуске и хранится
    # в зашифрованном виде. Переменная поддерживается как legacy-источник для
    # разовой миграции (будет проверена, зашифрована и сохранена).
    bot_token: str = ""
    allowed_telegram_user_ids: str = ""
    # Необязательный свой Bot API сервер (например, для локальных тестов).
    telegram_api_base_url: str = ""

    # Зашифрованное хранилище кредов.
    #   CREDENTIALS_DIR       — каталог файлов секретов (по умолчанию XDG data)
    #   CREDENTIALS_KEY_FILE  — файл мастер-ключа 0600 (по умолчанию XDG config)
    #   CREDENTIALS_MASTER_KEY — мастер-ключ (base64/hex) вместо файла; лучший
    #                            вариант для продакшена (Docker secrets/Vault)
    credentials_dir: str = ""
    credentials_key_file: str = ""
    credentials_master_key: str = ""

    # PostgreSQL. Если DATABASE_URL не задан, строка подключения собирается из
    # POSTGRES_* (удобно для docker compose).
    database_url: str = ""
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "workout"
    postgres_user: str = "workout"
    postgres_password: str = "workout"

    # Приложение
    app_timezone: str = "Europe/Moscow"
    log_level: str = "INFO"

    # Веб-интерфейс: чей дневник показывать по умолчанию. Можно не задавать,
    # если в базе один пользователь; также поддерживается ?user=<telegram_id>.
    web_telegram_user_id: str = ""
    web_public_url: str = ""

    @property
    def sqlalchemy_url(self) -> str:
        if self.database_url.strip():
            url = self.database_url.strip()
            if url.startswith("postgres://"):
                url = "postgresql+asyncpg://" + url[len("postgres://"):]
            elif url.startswith("postgresql://"):
                url = "postgresql+asyncpg://" + url[len("postgresql://"):]
            return url
        return (
            f"postgresql+asyncpg://{quote_plus(self.postgres_user)}:{quote_plus(self.postgres_password)}"
            f"@{self.postgres_host}:{self.postgres_port}/{quote(self.postgres_db, safe='')}"
        )

    @property
    def web_user_id(self) -> int | None:
        raw = self.web_telegram_user_id.strip()
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError as exc:
            raise ValueError("WEB_TELEGRAM_USER_ID должен быть числом (Telegram user id)") from exc

    @property
    def allowed_ids(self) -> frozenset[int]:
        result: set[int] = set()
        for chunk in self.allowed_telegram_user_ids.replace(";", ",").split(","):
            raw = chunk.strip()
            if not raw:
                continue
            try:
                result.add(int(raw))
            except ValueError as exc:
                raise ValueError(
                    "ALLOWED_TELEGRAM_USER_IDS должен содержать числовые id через запятую"
                ) from exc
        return frozenset(result)

    @property
    def timezone(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.app_timezone)
        except Exception as exc:  # ZoneInfoNotFoundError и т.п.
            raise ValueError(f"Неизвестный часовой пояс APP_TIMEZONE={self.app_timezone!r}") from exc


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
