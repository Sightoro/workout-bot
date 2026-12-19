"""End-to-end проверка бота и веб-API с настоящими процессами.

Запускает:
* фейковый Telegram Bot API сервер (long polling, sendMessage, getMe…);
* настоящий процесс бота (python -m app.bot, aiogram long polling);
* настоящий веб-сервер (uvicorn app.main:app) с тестовой PostgreSQL.

Требует TEST_DATABASE_URL (отдельная тестовая база), иначе модуль пропускается.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import pty
import select
import socket
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from tests.fake_telegram_server import FakeTelegramState, create_app

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()
if not TEST_DATABASE_URL:
    pytest.skip(
        "E2E-тесты пропущены: задайте TEST_DATABASE_URL (отдельную тестовую БД).",
        allow_module_level=True,
    )

REPO_ROOT = Path(__file__).resolve().parent.parent
TOKEN = "123456789:AAFakeTokenForTests_0123456789abcdef"
CHAT_ID = 555


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class FakeTelegramServer:
    def __init__(self, state: FakeTelegramState) -> None:
        self.state = state
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(
            create_app(state),
            host="127.0.0.1",
            port=self.port,
            log_level="warning",
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("Фейковый Telegram-сервер не запустился")
            time.sleep(0.02)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


@pytest.fixture(scope="module")
def fake_telegram():
    state = FakeTelegramState()
    server = FakeTelegramServer(state)
    server.start()
    try:
        yield state, server
    finally:
        server.stop()


class PtyProcess:
    """Процесс с псевдотерминалом — чтобы getpass думал, что запущен в TTY."""

    def __init__(self, args: list[str], *, env: dict[str, str], cwd: Path) -> None:
        master, slave = pty.openpty()

        def preexec() -> None:  # pragma: no cover - выполняется в дочернем процессе
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

        self.master = master
        self.proc = subprocess.Popen(
            args,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            cwd=str(cwd),
            preexec_fn=preexec,
            close_fds=True,
        )
        os.close(slave)
        self.buffer = b""

    def drain(self) -> None:
        while True:
            ready, _, _ = select.select([self.master], [], [], 0)
            if not ready:
                return
            try:
                chunk = os.read(self.master, 4096)
            except OSError:
                return
            if not chunk:
                return
            self.buffer += chunk

    def text(self) -> str:
        self.drain()
        return (
            self.buffer.decode("utf-8", errors="replace")
            .replace("\r\n", "\n")
            .replace("\r", "\n")
        )

    def read_until(self, needle: str, timeout: float = 20.0) -> str:
        deadline = time.monotonic() + timeout
        while needle not in self.text():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(
                    f"Не дождались {needle!r} за {timeout} сек. Вывод процесса:\n{self.text()}"
                )
            ready, _, _ = select.select([self.master], [], [], min(remaining, 0.2))
            if ready:
                try:
                    chunk = os.read(self.master, 4096)
                except OSError:
                    chunk = b""
                if chunk:
                    self.buffer += chunk
            elif self.proc.poll() is not None:
                # Процесс завершился — дочитываем остаток и выходим из цикла.
                try:
                    while True:
                        chunk = os.read(self.master, 4096)
                        if not chunk:
                            break
                        self.buffer += chunk
                except OSError:
                    pass
                break
        text = self.text()
        if needle not in text:
            raise AssertionError(
                f"Не дождались {needle!r}. Код выхода: {self.proc.poll()}. Вывод:\n{text}"
            )
        return text

    def write_line(self, line: str) -> None:
        os.write(self.master, (line + "\n").encode("utf-8"))

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        try:
            os.close(self.master)
        except OSError:
            pass


class LogFileProcess:
    def __init__(self, args: list[str], *, env: dict[str, str], cwd: Path, log_path: Path) -> None:
        self.log_path = log_path
        self._file = open(log_path, "ab", buffering=0)
        self.proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=self._file,
            stderr=subprocess.STDOUT,
            env=env,
            cwd=str(cwd),
        )

    def text(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def wait_for(self, needle: str, timeout: float = 20.0) -> str:
        deadline = time.monotonic() + timeout
        while needle not in self.text():
            if self.proc.poll() is not None and needle not in self.text():
                break
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
        output = self.text()
        if needle not in output:
            raise AssertionError(
                f"Не дождались {needle!r} в логе {self.log_path}. Код: {self.proc.poll()}. Лог:\n{output}"
            )
        return output

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self._file.close()


def _truncate_database() -> None:
    import asyncpg

    async def run() -> None:
        dsn = TEST_DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")
        connection = await asyncpg.connect(dsn)
        try:
            await connection.execute(
                "TRUNCATE TABLE exercise_aliases, canonical_exercises, set_groups, "
                "exercises, workouts, users RESTART IDENTITY CASCADE"
            )
        finally:
            await connection.close()

    asyncio.run(run())


class Stack:
    def __init__(self, state: FakeTelegramState, telegram_server: FakeTelegramServer, tmp_path: Path) -> None:
        self.state = state
        self.telegram = telegram_server
        self.tmp_path = tmp_path
        self.creds_dir = tmp_path / "credentials"
        self.keys_dir = tmp_path / "keys"
        self.key_file = self.keys_dir / "master.key"
        self.web_port = free_port()
        self.web_url = f"http://127.0.0.1:{self.web_port}"
        self.bot_process: PtyProcess | LogFileProcess | None = None
        self.web_process: LogFileProcess | None = None
        self.chat_id = CHAT_ID
        self._seen_messages = 0

    def env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.update(
            {
                "PYTHONUNBUFFERED": "1",
                "DATABASE_URL": TEST_DATABASE_URL,
                "APP_TIMEZONE": "Europe/Moscow",
                "LOG_LEVEL": "INFO",
                "WEB_TELEGRAM_USER_ID": "",
                "WEB_PUBLIC_URL": "",
                "BOT_TOKEN": "",
                "ALLOWED_TELEGRAM_USER_IDS": "",
                "CREDENTIALS_DIR": str(self.creds_dir),
                "CREDENTIALS_KEY_FILE": str(self.key_file),
                "CREDENTIALS_MASTER_KEY": "",
                "TELEGRAM_API_BASE_URL": self.telegram.base_url,
            }
        )
        return env

    def start_web(self) -> None:
        self.web_process = LogFileProcess(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.web_port),
                "--log-level",
                "warning",
            ],
            env=self.env(),
            cwd=REPO_ROOT,
            log_path=self.tmp_path / "web.log",
        )
        deadline = time.monotonic() + 25
        while True:
            try:
                if httpx.get(f"{self.web_url}/api/health", timeout=1).status_code == 200:
                    break
            except Exception:
                pass
            if time.monotonic() > deadline:
                raise AssertionError(f"Веб-сервер не поднялся:\n{self.web_process.text()}")
            time.sleep(0.1)
        _truncate_database()

    def start_bot_interactive_first_run(self) -> str:
        self.bot_process = PtyProcess(
            [sys.executable, "-m", "app.bot"],
            env=self.env(),
            cwd=REPO_ROOT,
        )
        self.bot_process.read_until("Токен бота ещё не сохранён")
        self.bot_process.read_until("Токен Telegram-бота")
        self.bot_process.write_line(TOKEN)
        self.bot_process.read_until("Бот @podhod_test_bot запущен")
        return self.bot_process.text()

    def stop_bot(self) -> None:
        if self.bot_process is not None:
            self.bot_process.stop()
            self.bot_process = None

    def stop(self) -> None:
        self.stop_bot()
        if self.web_process is not None:
            self.web_process.stop()
            self.web_process = None

    # ------------------------------------------------------------- Telegram
    def admin(self, method: str, path: str, **kwargs) -> dict:
        response = httpx.request(method, f"{self.telegram.base_url}{path}", timeout=10, **kwargs)
        response.raise_for_status()
        return response.json()

    def send_update(self, **payload) -> dict:
        payload.setdefault("chat_id", self.chat_id)
        payload.setdefault("user_id", self.chat_id)
        return self.admin("POST", "/_admin/send", json=payload)

    def send_text(self, text: str, **payload) -> dict:
        return self.send_update(type="message", text=text, **payload)

    def sent_messages(self) -> list[dict]:
        return self.admin("GET", "/_admin/sent", params={"chat_id": self.chat_id})["messages"]

    def next_reply(self, *, timeout: float = 15.0, after: int | None = None) -> dict:
        """Ждёт следующее новое сообщение от бота."""

        base = self._seen_messages if after is None else after
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            messages = self.sent_messages()
            if len(messages) > base:
                self._seen_messages = len(messages)
                return messages[base]
            if isinstance(self.bot_process, PtyProcess):
                self.bot_process.drain()
            time.sleep(0.05)
        bot_log = self.bot_process.text() if self.bot_process is not None else ""
        raise AssertionError(
            f"Бот не ответил за {timeout} сек. Уже отправлено: {self.sent_messages()!r}\n"
            f"Методы Telegram: {self.admin('GET', '/_admin/sent')['methods'][-12:]}, "
            f"ожидает обновлений: {self.admin('GET', '/_admin/sent')['pending_updates']}\n"
            f"Лог бота (хвост):\n{bot_log[-4000:]}"
        )

    def ask(self, text: str, **payload) -> str:
        """Отправляет сообщение и возвращает текст ответа бота."""

        before = len(self.sent_messages())
        self.send_update(text=text, **payload)
        reply = self.next_reply(after=before)
        return reply["text"]

    def ask_raw(self, **payload) -> str:
        before = len(self.sent_messages())
        self.send_update(**payload)
        reply = self.next_reply(after=before)
        return reply["text"]

    def api(self, path: str, **params) -> dict:
        response = httpx.get(f"{self.web_url}{path}", params=params, timeout=10)
        response.raise_for_status()
        return response.json()


@pytest.fixture()
def stack(fake_telegram, tmp_path):
    state, telegram_server = fake_telegram
    state.reset(token=TOKEN)
    state.bot_id = 123456789
    state.username = "podhod_test_bot"
    current = Stack(state, telegram_server, tmp_path)
    current.start_web()
    try:
        yield current
    finally:
        current.stop()


def test_bot_full_scenario_over_long_polling(stack: Stack) -> None:
    first_run_log = stack.start_bot_interactive_first_run()

    # Токен сохранён в зашифрованном виде, в логе его нет.
    token_file = stack.creds_dir / "bot_token.enc"
    assert token_file.exists()
    assert stack.key_file.exists()
    raw_token_file = token_file.read_text(encoding="utf-8")
    assert TOKEN not in raw_token_file
    assert TOKEN.split(":", 1)[1] not in raw_token_file
    assert TOKEN not in first_run_log
    assert oct(os.stat(token_file).st_mode & 0o777) == "0o600"
    assert oct(os.stat(stack.key_file).st_mode & 0o777) == "0o600"

    # Бот установил меню команд и зарегистрировался в getMe.
    sent_meta = stack.admin("GET", "/_admin/sent")
    assert "getMe" in sent_meta["methods"]
    assert "setMyCommands" in sent_meta["methods"]
    command_names = {item["command"] for item in sent_meta["commands"]}
    assert {"start", "help", "volleyball", "gym", "bodyweight", "undo"} <= command_names

    # /start — приветствие с кнопками быстрого ввода.
    before = len(stack.sent_messages())
    stack.send_text("/start")
    start_reply = stack.next_reply(after=before)
    assert "Подход" in start_reply["text"]
    assert "Волейбол" in start_reply["text"]
    assert start_reply["parse_mode"] == "HTML"
    keyboard = start_reply["reply_markup"]["keyboard"]
    button_texts = [button["text"] for row in keyboard for button in row]
    assert "🏐 Волейбол" in button_texts
    assert "🏋️ Зал" in button_texts
    assert "🤸 Свой вес" in button_texts

    # 1. Просто отметить волейбол с заметкой.
    volleyball_update = stack.send_text("Волейбол 2 часа")
    volleyball_msg_id = volleyball_update["message_id"]
    reply = stack.next_reply()["text"]
    assert "✅ Волейбол отмечен" in reply
    assert "2 часа" in reply

    # 2. Кнопка «Зал».
    assert "Тренировка в зале отмечена" in stack.ask("🏋️ Зал")

    # 3. Собственный вес с упражнениями.
    reply = stack.ask("С собственным весом: подтягивания 3x10, отжимания 3x15")
    assert "Тренировка сохранена" in reply
    assert "3 подх. × 10 повт. (свой вес)" in reply
    assert "Итого: 2 упражнения · 6 подходов · свой вес" in reply

    # 4. Несколько тренировок и дат в одном сообщении.
    reply = stack.ask("Вчера волейбол, сегодня зал: жим лёжа 80x6x3")
    assert "✅ Волейбол отмечен" in reply
    assert "✅ Тренировка сохранена" in reply
    assert "Жим лёжа" in reply
    assert "80 кг × 3 подх. × 6 повт." in reply

    # Проверяем, что всё сохранилось и доступно через веб-API.
    workouts = stack.api("/api/workouts", limit=100)
    assert workouts["total"] == 5
    assert any(w["kind"] == "volleyball" and w["note"] == "2 часа" for w in workouts["items"])
    assert any(
        w["kind"] == "gym" and w["exercises"] == [] for w in workouts["items"]
    )
    # Тренировка из вчерашнего дня: волейбол вчера, зал сегодня.
    dates = sorted({w["performed_on"] for w in workouts["items"]})
    assert len(dates) == 2
    yesterday_workouts = [w for w in workouts["items"] if w["performed_on"] == dates[0]]
    assert [w["kind"] for w in yesterday_workouts] == ["volleyball"]
    calendar = stack.api("/api/calendar", year=int(dates[1][:4]), month=int(dates[1][5:7]))
    days = {day["date"]: day for day in calendar["days"]}
    assert dates[0] in days and dates[1] in days
    # Вчера — волейбол (+ возможно волейбол из первого сообщения, если дата совпала).
    assert "volleyball" in days[dates[0]]["kinds"]
    assert "gym" in days[dates[1]]["kinds"]
    assert "bodyweight" in days[dates[1]]["kinds"]
    assert calendar["kind_totals"]["volleyball"] == 2
    assert calendar["kind_totals"]["bodyweight"] == 1

    # Веб-страница и статика отдаются (заглушка фронтенда).
    page = httpx.get(f"{stack.web_url}/", timeout=5)
    assert page.status_code == 200
    assert "Подход" in page.text and "calendarGrid" in page.text
    script = httpx.get(f"{stack.web_url}/static/app.js", timeout=5)
    assert script.status_code == 200
    assert "KIND_META" in script.text and "#ffb26b" in script.text

    # 5. Редактирование сообщения обновляет тренировку, а не создаёт дубль.
    stack.send_update(type="edited_message", message_id=volleyball_msg_id, text="Волейбол 3 часа")
    reply = stack.next_reply()["text"]
    assert "✏️ Тренировка обновлена" in reply
    assert "3 часа" in reply
    workouts = stack.api("/api/workouts", limit=100)
    assert workouts["total"] == 5
    assert any(w["kind"] == "volleyball" and w["note"] == "3 часа" for w in workouts["items"])
    assert not any(w["note"] == "2 часа" for w in workouts["items"])

    # Исправление на нераспознаваемый текст не ломает сохранённую тренировку.
    stack.send_update(type="edited_message", message_id=volleyball_msg_id, text="абракадабра")
    reply = stack.next_reply()["text"]
    assert "оставил предыдущую версию" in reply
    workouts = stack.api("/api/workouts", limit=100)
    assert workouts["total"] == 5
    assert any(w["note"] == "3 часа" for w in workouts["items"])

    # 6. Повторная доставка того же сообщения (retry Telegram) не создаёт дубль.
    stack.send_update(type="message", message_id=volleyball_msg_id, text="Волейбол 3 часа")
    reply = stack.next_reply()["text"]
    assert "уже обработано" in reply
    assert stack.api("/api/workouts", limit=100)["total"] == 5

    # 7. /undo удаляет последнюю добавленную тренировку (последней была правка волейбола).
    reply = stack.ask("/undo")
    assert "Удалил последнюю тренировку" in reply
    assert "Волейбол" in reply
    assert stack.api("/api/workouts", limit=100)["total"] == 4

    # 8. Команды-виды.
    assert "Волейбол отмечен" in stack.ask("/volleyball вчера")
    reply = stack.ask("/gym приседания 100x5x5")
    assert "Тренировка сохранена" in reply and "Приседания" in reply
    reply = stack.ask("/bodyweight планка 3x60")
    assert "Планка" in reply and "свой вес" in reply

    # 9. Неизвестная команда, болтовня и непонятный текст — вежливые подсказки.
    assert "Не знаю такую команду" in stack.ask("/unknowncmd")
    # Привычный слэш перед кириллицей не ломает распознавание тренировки.
    assert "Волейбол отмечен" in stack.ask("/волейбол 2 часа")
    assert "Жим лёжа" in stack.ask("/Жим лёжа 90x6x3")
    assert "Привет" in stack.ask("привет")
    assert "Пожалуйста" in stack.ask("спасибо")
    assert "Подход" in stack.ask("❓ Помощь")
    unknown_reply = stack.ask("абракадабра")
    assert "Не получилось понять" in unknown_reply
    assert "Волейбол" in unknown_reply
    partial_reply = stack.ask("Волейбол и зал: жим лёжа 80x6x101")
    assert "Волейбол отмечен" in partial_reply
    assert "80x6x101" in partial_reply

    # 10. Медиа: без подписи — подсказка, с подписью — сохраняем как тренировку.
    assert "Я понимаю текст" in stack.ask_raw(type="photo")
    reply = stack.ask_raw(type="photo", caption="Зал: жим лёжа 85x5x3")
    assert "Тренировка сохранена" in reply
    latest = stack.api("/api/workouts", limit=1)["items"][0]
    assert latest["source"] == "caption"
    assert latest["kind"] == "gym"
    assert latest["exercises"][0]["groups"][0]["weight_kg"] == 85.0

    # 11. Голосовые: без расшифровки просим текст; с расшифровкой — сохраняем.
    assert "не передал его текстовую расшифровку" in stack.ask_raw(type="voice", voice=True)
    reply = stack.ask_raw(
        type="voice",
        voice=True,
        voice_extra={"transcript": "Вчера волейбол 2 часа"},
    )
    assert "🎙 Распознано" in reply
    assert "Волейбол отмечен" in reply
    voice_workouts = [
        item for item in stack.api("/api/workouts", limit=100)["items"] if item["source"] == "voice"
    ]
    assert len(voice_workouts) == 1
    assert voice_workouts[0]["kind"] == "volleyball"
    assert voice_workouts[0]["note"] == "2 часа"

    # 12. Заполнение задним числом.
    reply = stack.ask("12.03.2025 зал: приседания 120x5x5")
    assert "12.03.2025" in reply
    assert "120 кг × 5 подх. × 5 повт." in reply
    backdated = [
        item
        for item in stack.api("/api/workouts", limit=100)["items"]
        if item["performed_on"] == "2025-03-12"
    ]
    assert len(backdated) == 1
    assert backdated[0]["kind"] == "gym"
    assert backdated[0]["exercises"][0]["name"] == "Приседания"
    assert backdated[0]["exercises"][0]["groups"][0]["weight_kg"] == 120.0

    total_before = stack.api("/api/workouts", limit=100)["total"]
    reply = stack.ask("завтра волейбол")
    assert "в будущем" in reply
    assert stack.api("/api/workouts", limit=100)["total"] == total_before

    reply = stack.ask("3 дня назад волейбол 2 часа")
    assert "Волейбол отмечен" in reply
    assert "2 часа" in reply
    reply = stack.ask("/gym 1-го декабря 2025 жим лёжа 75x5x3")
    assert "01.12.2025" in reply
    assert "Жим лёжа" in reply
    december_2025 = [
        item
        for item in stack.api("/api/workouts", limit=100)["items"]
        if item["performed_on"] == "2025-12-01"
    ]
    assert len(december_2025) == 1 and december_2025[0]["kind"] == "gym"

    # Календарь и журнал консистентны по количеству.
    final_workouts = stack.api("/api/workouts", limit=100)
    assert final_workouts["total"] >= 11
    backdated_calendar = stack.api("/api/calendar", year=2025, month=3)
    assert [day["date"] for day in backdated_calendar["days"]] == ["2025-03-12"]
    assert backdated_calendar["kind_totals"] == {"gym": 1}


def test_token_cli_and_restart_do_not_ask_token_again(fake_telegram, tmp_path) -> None:
    state, telegram_server = fake_telegram
    state.reset(token=TOKEN)
    state.bot_id = 123456789
    state.username = "podhod_test_bot"
    current = Stack(state, telegram_server, tmp_path)
    current.start_web()
    try:
        # 1. Без токена и без TTY бот не зависает, а завершается с инструкцией.
        first = subprocess.run(
            [sys.executable, "-m", "app.bot"],
            cwd=str(REPO_ROOT),
            env=current.env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert first.returncode == 0, first.stdout + first.stderr
        output = first.stdout + first.stderr
        assert "app.credentials login" in output
        assert "docker compose run --rm bot" in output
        assert "Токен бота ещё не сохранён" not in output

        # 2. Статус хранилища пуст.
        status = subprocess.run(
            [sys.executable, "-m", "app.credentials", "status"],
            cwd=str(REPO_ROOT),
            env=current.env(),
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert status.returncode == 0
        assert "не сохранён" in status.stdout

        # 3. CLI login в TTY: сначала неверный формат — ошибка и код 1.
        bad_login = PtyProcess(
            [sys.executable, "-m", "app.credentials", "login"],
            env=current.env(),
            cwd=REPO_ROOT,
        )
        bad_login.read_until("Токен Telegram-бота")
        bad_login.write_line("не-токен")
        bad_login.read_until("Токен должен быть в формате")
        assert bad_login.proc.wait(timeout=15) == 1
        bad_login.stop()
        assert not (current.creds_dir / "bot_token.enc").exists()

        # 4. CLI login с правильным токеном: проверка через getMe и сохранение.
        login = PtyProcess(
            [sys.executable, "-m", "app.credentials", "login"],
            env=current.env(),
            cwd=REPO_ROOT,
        )
        login.read_until("Токен Telegram-бота")
        login.write_line(TOKEN)
        login.read_until("сохранён в зашифрованном виде")
        login.read_until("@podhod_test_bot")
        assert login.proc.wait(timeout=15) == 0
        login_text = login.text()
        assert TOKEN not in login_text
        login.stop()

        token_file = current.creds_dir / "bot_token.enc"
        assert token_file.exists()
        assert TOKEN not in token_file.read_text(encoding="utf-8")

        # 5. status показывает маску, а не токен.
        status = subprocess.run(
            [sys.executable, "-m", "app.credentials", "status"],
            cwd=str(REPO_ROOT),
            env=current.env(),
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert status.returncode == 0
        assert "сохранён и расшифровывается" in status.stdout
        assert "123456789:••••••••" in status.stdout
        assert TOKEN not in status.stdout

        # 6. Обычный запуск без TTY подхватывает токен из хранилища и работает.
        bot = LogFileProcess(
            [sys.executable, "-m", "app.bot"],
            env=current.env(),
            cwd=REPO_ROOT,
            log_path=tmp_path / "bot_restart.log",
        )
        current.bot_process = bot
        log = bot.wait_for("Бот @podhod_test_bot запущен")
        assert "Токен бота ещё не сохранён" not in log
        assert "Токен Telegram-бота" not in log
        assert TOKEN not in log
        # Бот отвечает на сообщения.
        assert "Волейбол отмечен" in current.ask("Волейбол")
        assert current.api("/api/workouts")["total"] == 1
        bot.stop()
        current.bot_process = None

        # 7. Отозванный/неверный токен: CLI login не сохраняет его.
        state.token = "111111111:AAOtherValidLookingToken_0123456789abcd"
        rejected = PtyProcess(
            [sys.executable, "-m", "app.credentials", "login"],
            env=current.env(),
            cwd=REPO_ROOT,
        )
        rejected.read_until("Токен Telegram-бота")
        rejected.write_line(TOKEN)
        rejected.read_until("Telegram отклонил токен")
        assert rejected.proc.wait(timeout=15) == 1
        rejected.stop()
        # В хранилище остался прежний (валидный для старого сервера) токен.
        assert TOKEN not in (current.creds_dir / "bot_token.enc").read_text(encoding="utf-8")
    finally:
        current.stop()
