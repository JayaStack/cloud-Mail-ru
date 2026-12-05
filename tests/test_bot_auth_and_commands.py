"""Tests for bot authorization middleware and command handlers."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.bot import AuthorizationMiddleware, create_bot
from app.config import Settings
from app.handlers.start import cmd_help, cmd_start
from app.handlers.status import BotRuntimeState, cmd_status


def _make_settings(**overrides: object) -> Settings:
    defaults = {
        "bot_token": "123456:TEST_TOKEN",
        "channel_id": -1001234567890,
        "authorized_user_ids": frozenset({1001}),
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _make_message(user_id: int | None) -> SimpleNamespace:
    from aiogram.types import Message

    msg = AsyncMock(spec=Message)
    msg.from_user = SimpleNamespace(id=user_id) if user_id is not None else None
    msg.answer = AsyncMock()
    return msg


async def test_auth_middleware_allows_authorized_user() -> None:
    middleware = AuthorizationMiddleware(frozenset({1001}))
    handler = AsyncMock(return_value="ok")
    msg = _make_message(1001)

    result = await middleware(handler, msg, {})

    assert result == "ok"
    handler.assert_awaited_once()
    msg.answer.assert_not_awaited()


async def test_auth_middleware_rejects_unauthorized_user() -> None:
    middleware = AuthorizationMiddleware(frozenset({1001}))
    handler = AsyncMock(return_value="ok")
    msg = _make_message(9999)

    result = await middleware(handler, msg, {})

    assert result is None
    handler.assert_not_awaited()
    msg.answer.assert_awaited_once()
    assert "not authorized" in msg.answer.call_args.args[0].lower()


async def test_cmd_start_and_help() -> None:
    settings = _make_settings()
    msg = _make_message(1001)

    await cmd_start(msg, settings)
    assert "Cloud Mail.ru" in msg.answer.call_args.args[0]

    msg.answer.reset_mock()
    await cmd_help(msg, settings)
    assert "How to use this bot" in msg.answer.call_args.args[0]
    assert "50 MB" in msg.answer.call_args.args[0]


async def test_cmd_status() -> None:
    settings = _make_settings(max_concurrent_downloads=3)
    state = BotRuntimeState(active_downloads=1, completed_transfers=4, failed_transfers=1)
    msg = _make_message(1001)

    await cmd_status(msg, settings, state)
    text = msg.answer.call_args.args[0]
    assert "Online" in text
    assert "1 / 3" in text
    assert "4" in text


async def test_create_bot_with_custom_api_server() -> None:
    settings = _make_settings(telegram_api_base_url="http://localhost:8081")
    bot = create_bot(settings)
    try:
        assert bot.session.api.base == "http://localhost:8081/bot{token}/{method}"
    finally:
        await bot.session.close()


async def test_ipv4_session_retries_on_network_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.exceptions import TelegramNetworkError
    from aiogram.methods import GetMe
    from app.bot import IPv4AiohttpSession

    async def fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)

    calls = 0

    async def fake_super_make_request(self: Any, bot: Any, method: Any, timeout: Any = None) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TelegramNetworkError(method=method, message="Connection reset by peer")
        return "ok"

    monkeypatch.setattr(AiohttpSession, "make_request", fake_super_make_request)

    session = IPv4AiohttpSession(max_retries=3)
    result = await session.make_request(AsyncMock(), GetMe())
    assert result == "ok"
    assert calls == 2
