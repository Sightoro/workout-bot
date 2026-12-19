import base64
import json
import logging
import os
import stat
import types

import pytest

from app import credentials as creds
from app.credentials import (
    BOT_TOKEN_SECRET,
    CredentialsError,
    SecretRedactionFilter,
    SecretStore,
    TokenFormatError,
    TokenRejectedError,
    TokenResolutionError,
    TokenVerificationError,
    _cli_login,
    load_bot_token,
    mask_token,
    normalize_bot_token,
    parse_master_key,
    resolve_bot_token,
    save_bot_token,
    verify_bot_token,  # noqa: F401  (реэкспорт для патча)
)

GOOD_TOKEN = "123456789:AAFakeTokenForTests_0123456789abcdef"
GOOD_TOKEN_2 = "987654321:AAAnotherTokenForTests_0123456789abcde"


def make_store(tmp_path, **kwargs) -> SecretStore:
    return SecretStore(
        directory=tmp_path / "credentials",
        key_file=tmp_path / "keys" / "master.key",
        **kwargs,
    )


def env_key(byte: int = 7) -> str:
    return base64.b64encode(bytes([byte]) * 32).decode("ascii")


# ---------------------------------------------------------------------------
# Шифрование и файлы
# ---------------------------------------------------------------------------


def test_save_and_load_roundtrip_encrypts_and_sets_permissions(tmp_path) -> None:
    store = make_store(tmp_path)
    path = store.save(BOT_TOKEN_SECRET, GOOD_TOKEN)

    assert path.exists()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path / "credentials").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(tmp_path / "keys").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(tmp_path / "keys" / "master.key").st_mode) == 0o600

    raw = path.read_text(encoding="utf-8")
    assert GOOD_TOKEN not in raw
    assert GOOD_TOKEN.split(":")[1] not in raw
    envelope = json.loads(raw)
    assert envelope["version"] == 1
    assert envelope["algorithm"] == "AES-256-GCM"
    assert envelope["saved_at"]

    assert store.load(BOT_TOKEN_SECRET) == GOOD_TOKEN
    assert load_bot_token(store) == GOOD_TOKEN

    # Новый экземпляр хранилища читает те же файлы (перезапуск бота).
    assert load_bot_token(make_store(tmp_path)) == GOOD_TOKEN


def test_nonce_is_random_so_ciphertexts_differ(tmp_path) -> None:
    store = make_store(tmp_path)
    store.save(BOT_TOKEN_SECRET, GOOD_TOKEN)
    first = json.loads(store._secret_path(BOT_TOKEN_SECRET).read_text())
    store.save(BOT_TOKEN_SECRET, GOOD_TOKEN)
    second = json.loads(store._secret_path(BOT_TOKEN_SECRET).read_text())
    assert first["nonce"] != second["nonce"]
    assert first["ciphertext"] != second["ciphertext"]
    assert store.load(BOT_TOKEN_SECRET) == GOOD_TOKEN


def test_tampered_ciphertext_is_detected(tmp_path) -> None:
    store = make_store(tmp_path)
    path = store.save(BOT_TOKEN_SECRET, GOOD_TOKEN)
    envelope = json.loads(path.read_text())
    ciphertext = bytearray(base64.b64decode(envelope["ciphertext"]))
    ciphertext[0] ^= 0xFF
    envelope["ciphertext"] = base64.b64encode(bytes(ciphertext)).decode()
    path.write_text(json.dumps(envelope))

    with pytest.raises(CredentialsError, match="расшифровать"):
        store.load(BOT_TOKEN_SECRET)
    status = store.status(BOT_TOKEN_SECRET)
    assert status.exists and not status.valid and status.error


def test_wrong_key_cannot_decrypt(tmp_path) -> None:
    store = make_store(tmp_path)
    store.save(BOT_TOKEN_SECRET, GOOD_TOKEN)
    other = SecretStore(
        directory=tmp_path / "credentials",
        key_file=tmp_path / "other" / "master.key",
    )
    with pytest.raises(CredentialsError):
        other.load(BOT_TOKEN_SECRET)


def test_secret_is_bound_to_name_via_aad(tmp_path) -> None:
    store = make_store(tmp_path)
    store.save("first", "value-one")
    # Переставляем шифртекст под другое имя — AAD не совпадёт.
    source = store._secret_path("first")
    target = store._secret_path("second")
    target.write_text(source.read_text())
    with pytest.raises(CredentialsError, match="расшифровать"):
        store.load("second")


def test_env_master_key_takes_precedence_and_is_not_written_to_disk(tmp_path) -> None:
    store = make_store(tmp_path, master_key=env_key(1))
    store.save(BOT_TOKEN_SECRET, GOOD_TOKEN)
    assert store.uses_env_key
    assert store.key_source() == "env:CREDENTIALS_MASTER_KEY"
    assert not (tmp_path / "keys" / "master.key").exists()
    assert store.load(BOT_TOKEN_SECRET) == GOOD_TOKEN

    same = make_store(tmp_path, master_key=env_key(1))
    assert same.load(BOT_TOKEN_SECRET) == GOOD_TOKEN
    different = make_store(tmp_path, master_key=env_key(2))
    with pytest.raises(CredentialsError):
        different.load(BOT_TOKEN_SECRET)


def test_master_key_formats() -> None:
    raw = bytes(range(32))
    assert parse_master_key(base64.b64encode(raw).decode()) == raw
    assert parse_master_key(base64.urlsafe_b64encode(raw).decode().rstrip("=")) == raw
    assert parse_master_key(raw.hex()) == raw
    with pytest.raises(CredentialsError):
        parse_master_key("")
    with pytest.raises(CredentialsError):
        parse_master_key("too-short")
    with pytest.raises(CredentialsError):
        parse_master_key(base64.b64encode(b"x" * 16).decode())


def test_invalid_secret_name_rejected(tmp_path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(CredentialsError):
        store.save("../escape", "x")
    with pytest.raises(CredentialsError):
        store.load("Bad-Name")


def test_status_and_delete_do_not_leak_secret(tmp_path) -> None:
    store = make_store(tmp_path)
    assert store.status(BOT_TOKEN_SECRET).exists is False
    store.save(BOT_TOKEN_SECRET, GOOD_TOKEN)
    status = store.status(BOT_TOKEN_SECRET)
    assert status.exists and status.valid and status.error is None
    assert status.saved_at
    assert GOOD_TOKEN not in repr(status)
    assert store.delete(BOT_TOKEN_SECRET) is True
    assert store.delete(BOT_TOKEN_SECRET) is False
    assert store.load(BOT_TOKEN_SECRET) is None


def test_rotate_key_reencrypts_secrets_with_file_key(tmp_path) -> None:
    store = make_store(tmp_path)
    store.save(BOT_TOKEN_SECRET, GOOD_TOKEN)
    store.save("other", "second-secret")
    old_key = (tmp_path / "keys" / "master.key").read_text()
    old_cipher = json.loads(store._secret_path(BOT_TOKEN_SECRET).read_text())["ciphertext"]

    rotated = store.rotate_key()
    assert sorted(rotated) == ["bot_token", "other"]
    new_key = (tmp_path / "keys" / "master.key").read_text()
    assert new_key != old_key
    new_cipher = json.loads(store._secret_path(BOT_TOKEN_SECRET).read_text())["ciphertext"]
    assert new_cipher != old_cipher

    reloaded = make_store(tmp_path)
    assert reloaded.load(BOT_TOKEN_SECRET) == GOOD_TOKEN
    assert reloaded.load("other") == "second-secret"


def test_rotate_key_with_env_key_is_rejected(tmp_path) -> None:
    store = make_store(tmp_path, master_key=env_key(3))
    store.save(BOT_TOKEN_SECRET, GOOD_TOKEN)
    with pytest.raises(CredentialsError, match="CREDENTIALS_MASTER_KEY"):
        store.rotate_key()


# ---------------------------------------------------------------------------
# Токен: формат и маскирование
# ---------------------------------------------------------------------------


def test_normalize_bot_token() -> None:
    assert normalize_bot_token(f"  {GOOD_TOKEN}\n") == GOOD_TOKEN
    for bad in ("", "   ", "not-a-token", "123:short", "123456789:has space in token value",
                "123456789:AA" + "x" * 5, "abcdef:AA" + "x" * 30):
        with pytest.raises(TokenFormatError):
            normalize_bot_token(bad)
    # Текст ошибки не раскрывает сам токен.
    try:
        normalize_bot_token("555555555:" + "x" * 5)
    except TokenFormatError as exc:
        assert "555555555" not in str(exc)
        assert "xxxxx" not in str(exc)


def test_mask_token_hides_secret_part() -> None:
    masked = mask_token(GOOD_TOKEN)
    assert masked.startswith("123456789:")
    assert GOOD_TOKEN.split(":")[1] not in masked
    assert masked == "123456789:••••••••"


def test_save_bot_token_validates_format(tmp_path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(TokenFormatError):
        save_bot_token(store, "bad")
    assert store.load(BOT_TOKEN_SECRET) is None
    assert save_bot_token(store, GOOD_TOKEN) == GOOD_TOKEN


# ---------------------------------------------------------------------------
# resolve_bot_token: хранилище → env → интерактивный ввод
# ---------------------------------------------------------------------------


class VerifyRecorder:
    def __init__(self, result=(42, "podhod_test_bot")) -> None:
        self.calls: list[str] = []
        self.result = result
        self.errors: list[Exception] = []

    async def __call__(self, token: str):
        self.calls.append(token)
        if self.errors:
            raise self.errors.pop(0)
        return self.result


async def test_resolve_uses_stored_token_without_prompt_or_verify(tmp_path) -> None:
    store = make_store(tmp_path)
    save_bot_token(store, GOOD_TOKEN)
    verify = VerifyRecorder()

    def forbidden_prompt(_prompt: str) -> str:
        raise AssertionError("prompt не должен вызываться")

    resolution = await resolve_bot_token(
        store,
        interactive=True,
        verify=verify,
        prompt=forbidden_prompt,
        echo=lambda _message: None,
    )
    assert resolution.source == "store"
    assert resolution.token == GOOD_TOKEN
    assert verify.calls == []


async def test_resolve_migrates_env_token_encrypts_and_reuses(tmp_path) -> None:
    store = make_store(tmp_path)
    verify = VerifyRecorder()
    messages: list[str] = []

    resolution = await resolve_bot_token(
        store,
        env_token=GOOD_TOKEN,
        interactive=False,
        verify=verify,
        echo=messages.append,
    )
    assert resolution.source == "env"
    assert resolution.token == GOOD_TOKEN
    assert resolution.username == "podhod_test_bot"
    assert verify.calls == [GOOD_TOKEN]
    assert load_bot_token(store) == GOOD_TOKEN
    assert GOOD_TOKEN not in store._secret_path(BOT_TOKEN_SECRET).read_text()
    assert any("зашифрованном" in message for message in messages)

    # Повторный запуск уже не обращается к Telegram и не зависит от env.
    verify_again = VerifyRecorder()
    second = await resolve_bot_token(
        store,
        env_token="",
        interactive=False,
        verify=verify_again,
        echo=lambda _message: None,
    )
    assert second.source == "store"
    assert verify_again.calls == []


async def test_resolve_env_rejected_token_raises(tmp_path) -> None:
    store = make_store(tmp_path)
    verify = VerifyRecorder()
    verify.errors.append(TokenRejectedError("отклонён"))
    with pytest.raises(TokenResolutionError, match="BOT_TOKEN"):
        await resolve_bot_token(
            store,
            env_token=GOOD_TOKEN,
            interactive=False,
            verify=verify,
            echo=lambda _message: None,
        )
    assert store.load(BOT_TOKEN_SECRET) is None


async def test_resolve_non_interactive_without_token_explains_how_to_login(tmp_path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(TokenResolutionError) as exc_info:
        await resolve_bot_token(
            store,
            env_token="",
            interactive=False,
            verify=VerifyRecorder(),
            echo=lambda _message: None,
        )
    message = str(exc_info.value)
    assert "app.credentials login" in message
    assert "docker compose run --rm bot" in message


async def test_resolve_interactive_prompts_verifies_and_stores(tmp_path) -> None:
    store = make_store(tmp_path)
    verify = VerifyRecorder()
    answers = iter(["не токен", GOOD_TOKEN])
    prompts: list[str] = []
    messages: list[str] = []

    def fake_prompt(text: str) -> str:
        prompts.append(text)
        return next(answers)

    resolution = await resolve_bot_token(
        store,
        interactive=True,
        verify=verify,
        prompt=fake_prompt,
        echo=messages.append,
    )
    assert resolution.source == "prompt"
    assert resolution.token == GOOD_TOKEN
    assert resolution.bot_id == 42
    assert len(prompts) == 2  # первая попытка — неверный формат
    assert verify.calls == [GOOD_TOKEN]  # неверный формат не отправлялся в Telegram
    assert load_bot_token(store) == GOOD_TOKEN
    assert any("сохранён" in message for message in messages)
    assert not any(GOOD_TOKEN in message for message in messages)


async def test_resolve_interactive_retries_after_telegram_rejection(tmp_path) -> None:
    store = make_store(tmp_path)
    verify = VerifyRecorder()
    verify.errors.append(TokenRejectedError("неверный токен"))
    answers = iter([GOOD_TOKEN, GOOD_TOKEN_2])

    resolution = await resolve_bot_token(
        store,
        interactive=True,
        verify=verify,
        prompt=lambda _text: next(answers),
        echo=lambda _message: None,
    )
    assert resolution.token == GOOD_TOKEN_2
    assert verify.calls == [GOOD_TOKEN, GOOD_TOKEN_2]
    assert load_bot_token(store) == GOOD_TOKEN_2


async def test_resolve_interactive_gives_up_after_max_attempts(tmp_path) -> None:
    store = make_store(tmp_path)
    verify = VerifyRecorder()
    verify.errors.extend([TokenRejectedError("раз"), TokenRejectedError("два")])
    answers = iter([GOOD_TOKEN, GOOD_TOKEN_2])
    with pytest.raises(TokenResolutionError, match="Не удалось получить корректный токен"):
        await resolve_bot_token(
            store,
            interactive=True,
            verify=verify,
            prompt=lambda _text: next(answers),
            echo=lambda _message: None,
            max_attempts=2,
        )
    assert load_bot_token(store) is None


async def test_resolve_interactive_network_error_is_not_retried_as_input(tmp_path) -> None:
    store = make_store(tmp_path)
    verify = VerifyRecorder()
    verify.errors.append(TokenVerificationError("нет сети"))
    prompts = 0

    def fake_prompt(_text: str) -> str:
        nonlocal prompts
        prompts += 1
        return GOOD_TOKEN

    with pytest.raises(TokenResolutionError, match="нет сети"):
        await resolve_bot_token(
            store,
            interactive=True,
            verify=verify,
            prompt=fake_prompt,
            echo=lambda _message: None,
        )
    assert prompts == 1
    assert load_bot_token(store) is None


async def test_resolve_corrupted_store_can_be_replaced_interactively(tmp_path) -> None:
    store = make_store(tmp_path)
    path = store.save(BOT_TOKEN_SECRET, GOOD_TOKEN)
    path.write_text("{broken json")
    messages: list[str] = []

    with pytest.raises(TokenResolutionError, match="повреждён"):
        await resolve_bot_token(
            store,
            interactive=False,
            verify=VerifyRecorder(),
            echo=lambda _message: None,
        )

    resolution = await resolve_bot_token(
        store,
        interactive=True,
        verify=VerifyRecorder(),
        prompt=lambda _text: GOOD_TOKEN_2,
        echo=messages.append,
    )
    assert resolution.token == GOOD_TOKEN_2
    assert load_bot_token(store) == GOOD_TOKEN_2
    assert any("повреждён" in message for message in messages)


# ---------------------------------------------------------------------------
# Редактирование секретов в логах и CLI
# ---------------------------------------------------------------------------


def test_secret_redaction_filter() -> None:
    secret_filter = SecretRedactionFilter([GOOD_TOKEN])
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="POST https://api.telegram.org/bot%s/getMe failed",
        args=(GOOD_TOKEN,),
        exc_info=None,
    )
    assert secret_filter.filter(record) is True
    message = record.getMessage()
    assert GOOD_TOKEN not in message
    assert "<redacted>" in message


def test_cli_login_saves_encrypted_token(tmp_path, monkeypatch, capsys) -> None:
    store = make_store(tmp_path)
    settings = types.SimpleNamespace(telegram_api_base_url="")
    monkeypatch.setattr(creds.getpass, "getpass", lambda _prompt="": GOOD_TOKEN)

    async def fake_verify(token: str, *, api_base_url: str = ""):
        assert token == GOOD_TOKEN
        return 42, "podhod_test_bot"

    monkeypatch.setattr(creds, "verify_bot_token", fake_verify)
    assert _cli_login(store, settings) == 0
    output = capsys.readouterr().out
    assert "@podhod_test_bot" in output
    assert GOOD_TOKEN not in output
    assert load_bot_token(store) == GOOD_TOKEN


def test_cli_login_rejects_invalid_and_rejected_tokens(tmp_path, monkeypatch, capsys) -> None:
    store = make_store(tmp_path)
    settings = types.SimpleNamespace(telegram_api_base_url="")
    monkeypatch.setattr(creds.getpass, "getpass", lambda _prompt="": "плохой токен")
    assert _cli_login(store, settings) == 1
    assert "Токен" in capsys.readouterr().out
    assert store.load(BOT_TOKEN_SECRET) is None

    monkeypatch.setattr(creds.getpass, "getpass", lambda _prompt="": GOOD_TOKEN)

    async def rejecting_verify(token: str, *, api_base_url: str = ""):
        raise TokenRejectedError("Telegram отклонил токен")

    monkeypatch.setattr(creds, "verify_bot_token", rejecting_verify)
    assert _cli_login(store, settings) == 1
    assert "отклонил" in capsys.readouterr().out
    assert store.load(BOT_TOKEN_SECRET) is None


def test_cli_status_and_logout(tmp_path, capsys) -> None:
    store = make_store(tmp_path)
    assert creds._cli_status(store) == 0
    out = capsys.readouterr().out
    assert "не сохранён" in out

    save_bot_token(store, GOOD_TOKEN)
    assert creds._cli_status(store) == 0
    out = capsys.readouterr().out
    assert "сохранён и расшифровывается" in out
    assert "123456789:••••••••" in out
    assert GOOD_TOKEN.split(":")[1] not in out

    assert creds._cli_logout(store) == 0
    assert "удалён" in capsys.readouterr().out
    assert creds._cli_logout(store) == 0
    assert "нет" in capsys.readouterr().out
