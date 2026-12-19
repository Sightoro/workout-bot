"""Мини-сервер Telegram Bot API для интеграционных тестов бота.

Реализует только методы, которые использует aiogram при long polling:
getMe, getUpdates, sendMessage, setMyCommands, deleteWebhook и т.п.
Плюс административные ручки /_admin/* для управления обновлениями из тестов.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class FakeTelegramState:
    def __init__(self) -> None:
        self.token: str = "123456789:AAFakeTokenForTests_0123456789abcdef"
        self.bot_id: int = 123456789
        self.username: str = "podhod_test_bot"
        self.first_name: str = "Подход Тест"
        self.updates: list[dict[str, Any]] = []
        self.next_update_id: int = 1
        self.next_message_id: int = 1000
        self.sent_messages: list[dict[str, Any]] = []
        self.methods: list[str] = []
        self.commands: list[dict[str, Any]] | None = None
        self.event = asyncio.Event()
        self.lock = asyncio.Lock()

    def reset(self, *, token: str | None = None) -> None:
        if token:
            self.token = token
            self.bot_id = int(token.split(":", 1)[0])
        self.updates = []
        self.next_update_id = 1
        self.next_message_id = 1000
        self.sent_messages = []
        self.methods = []
        self.commands = None
        self.event = asyncio.Event()

    def make_message(
        self,
        *,
        chat_id: int,
        user_id: int,
        message_id: int | None = None,
        text: str | None = None,
        caption: str | None = None,
        photo: bool = False,
        voice: bool = False,
        voice_extra: dict[str, Any] | None = None,
        date_ts: int | None = None,
        first_name: str = "Тест",
        username: str = "tester",
        edited: bool = False,
    ) -> dict[str, Any]:
        if message_id is None:
            self.next_message_id += 1
            message_id = self.next_message_id
        message: dict[str, Any] = {
            "message_id": message_id,
            "date": int(date_ts if date_ts is not None else time.time()),
            "chat": {"id": chat_id, "type": "private"},
            "from": {
                "id": user_id,
                "is_bot": False,
                "first_name": first_name,
                "username": username,
            },
        }
        if text is not None:
            message["text"] = text
        if caption is not None:
            message["caption"] = caption
        if photo:
            message["photo"] = [
                {"file_id": "photo-file", "file_unique_id": "photo-unique", "width": 90, "height": 90}
            ]
        if voice:
            message["voice"] = {
                "file_id": "voice-file",
                "file_unique_id": "voice-unique",
                "duration": 3,
                **(voice_extra or {}),
            }
        if edited:
            message["edit_date"] = int(time.time())
        return message


def create_app(state: FakeTelegramState) -> FastAPI:
    app = FastAPI()

    def _check_token(token: str) -> JSONResponse | None:
        if token != state.token:
            return JSONResponse(
                {"ok": False, "error_code": 401, "description": "Unauthorized"},
                status_code=401,
            )
        return None

    @app.post("/bot{token}/{method}")
    async def bot_method(token: str, method: str, request: Request) -> Any:
        rejected = _check_token(token)
        if rejected is not None:
            return rejected
        payload: dict[str, Any] = {}
        content_type = (request.headers.get("content-type") or "").lower()
        raw_body = await request.body()
        if "application/json" in content_type:
            try:
                import json as _json

                parsed = _json.loads(raw_body.decode("utf-8") or "{}")
                if isinstance(parsed, dict):
                    payload = parsed
            except Exception:
                payload = {}
        elif "application/x-www-form-urlencoded" in content_type:
            from urllib.parse import parse_qs
            import json as _json

            for key, values in parse_qs(raw_body.decode("utf-8"), keep_blank_values=True).items():
                value = values[-1] if values else ""
                if key in ("commands", "reply_markup", "allowed_updates"):
                    try:
                        payload[key] = _json.loads(value)
                    except Exception:
                        payload[key] = value
                else:
                    payload[key] = value
        state.methods.append(method)

        if method == "getMe":
            return {
                "ok": True,
                "result": {
                    "id": state.bot_id,
                    "is_bot": True,
                    "first_name": state.first_name,
                    "username": state.username,
                    "can_join_groups": True,
                    "can_read_all_group_messages": False,
                    "supports_inline_queries": False,
                    "supports_guest_queries": False,
                    "needs_inline_query_location": False,
                    "can_connect_to_business": False,
                    "has_main_web_app": False,
                    "has_topics_enabled": False,
                    "allows_users_to_create_topics": False,
                    "has_topic_sidebar": False,
                    "can_manage_bots": False,
                    "supports_join_request_queries": False,
                },
            }
        if method == "getUpdates":
            offset = int(payload.get("offset") or 0)
            timeout = min(float(payload.get("timeout") or 0), 0.25)
            if offset:
                async with state.lock:
                    state.updates = [u for u in state.updates if u["update_id"] >= offset]
            deadline = time.monotonic() + timeout
            while True:
                async with state.lock:
                    pending = [u for u in state.updates if u["update_id"] >= offset]
                if pending:
                    return {"ok": True, "result": pending}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"ok": True, "result": []}
                state.event.clear()
                try:
                    await asyncio.wait_for(state.event.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    return {"ok": True, "result": []}
        if method == "sendMessage":
            chat_id = payload.get("chat_id")
            if isinstance(chat_id, str) and chat_id.lstrip("-").isdigit():
                chat_id = int(chat_id)
            message_id = state.next_message_id + 1
            state.next_message_id = message_id
            record = {
                "chat_id": chat_id,
                "text": payload.get("text", ""),
                "parse_mode": payload.get("parse_mode"),
                "reply_markup": payload.get("reply_markup"),
                "disable_web_page_preview": payload.get("disable_web_page_preview"),
                "message_id": message_id,
            }
            state.sent_messages.append(record)
            return {
                "ok": True,
                "result": {
                    "message_id": message_id,
                    "date": int(time.time()),
                    "chat": {"id": chat_id, "type": "private"},
                    "from": {
                        "id": state.bot_id,
                        "is_bot": True,
                        "first_name": state.first_name,
                        "username": state.username,
                    },
                    "text": record["text"],
                },
            }
        if method == "setMyCommands":
            state.commands = payload.get("commands") or []
            return {"ok": True, "result": True}
        if method in ("deleteWebhook", "answerCallbackQuery", "sendChatAction"):
            return {"ok": True, "result": True}
        if method == "getWebhookInfo":
            return {
                "ok": True,
                "result": {"url": "", "has_custom_certificate": False, "pending_update_count": 0},
            }
        return {"ok": True, "result": True}

    @app.get("/_admin/health")
    async def admin_health() -> dict[str, Any]:
        return {"ok": True, "username": state.username}

    @app.post("/_admin/reset")
    async def admin_reset(request: Request) -> dict[str, Any]:
        payload = await request.json() if await request.body() else {}
        state.reset(token=payload.get("token"))
        return {"ok": True}

    @app.post("/_admin/send")
    async def admin_send(request: Request) -> dict[str, Any]:
        payload = await request.json()
        kind = payload.get("type", "message")
        edited = kind in ("edited_message", "edited_caption") or bool(payload.get("edited"))
        message = state.make_message(
            chat_id=payload.get("chat_id", payload.get("user_id", 555)),
            user_id=payload.get("user_id", 555),
            message_id=payload.get("message_id"),
            text=payload.get("text"),
            caption=payload.get("caption"),
            photo=bool(payload.get("photo")) or kind in ("photo", "photo_caption", "edited_caption"),
            voice=bool(payload.get("voice")),
            voice_extra=payload.get("voice_extra"),
            date_ts=payload.get("date_ts"),
            first_name=payload.get("first_name", "Тест"),
            username=payload.get("username", "tester"),
            edited=edited,
        )
        update_field = "edited_message" if edited else "message"
        async with state.lock:
            update = {
                "update_id": state.next_update_id,
                update_field: message,
            }
            state.next_update_id += 1
            state.updates.append(update)
        state.event.set()
        return {"ok": True, "update_id": update["update_id"], "message_id": message["message_id"]}

    @app.get("/_admin/sent")
    async def admin_sent(chat_id: int | None = None) -> dict[str, Any]:
        messages = state.sent_messages
        if chat_id is not None:
            messages = [m for m in messages if str(m["chat_id"]) == str(chat_id)]
        return {
            "ok": True,
            "messages": messages,
            "methods": state.methods,
            "commands": state.commands,
            "pending_updates": len(state.updates),
        }

    @app.post("/_admin/clear_sent")
    async def admin_clear_sent() -> dict[str, Any]:
        state.sent_messages.clear()
        return {"ok": True}

    return app
