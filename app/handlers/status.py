"""Handler for the /status command."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.config import Settings

router = Router(name="status")


@dataclass
class BotRuntimeState:
    """Tracks runtime metrics for /status reporting and duplicate prevention."""

    started_at: float = field(default_factory=time.monotonic)
    active_downloads: int = 0
    completed_transfers: int = 0
    failed_transfers: int = 0
    in_flight_urls: set[str] = field(default_factory=set)
    active_tasks: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    task_chats: dict[str, int] = field(default_factory=dict)

    @property
    def uptime_seconds(self) -> int:
        return int(time.monotonic() - self.started_at)


def _format_uptime(seconds: int) -> str:
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


@router.message(Command("status"))
async def cmd_status(
    message: Message,
    settings: Settings,
    runtime_state: BotRuntimeState,
) -> None:
    """Handle the /status command."""
    limit_mb = settings.effective_telegram_limit_bytes // (1024 * 1024)
    api_mode = "Self-hosted Bot API" if settings.uses_local_bot_api else "Official Bot API"
    channel_display = f"<code>{settings.channel_id}</code>" if settings.channel_id is not None else "Disabled"
    chat_display = "Enabled" if settings.send_to_chat else "Disabled"
    await message.answer(
        "<b>Bot Status: Online</b>\n\n"
        f"• <b>Uptime:</b> {_format_uptime(runtime_state.uptime_seconds)}\n"
        f"• <b>Send to bot chat:</b> {chat_display}\n"
        f"• <b>Target channel:</b> {channel_display}\n"
        f"• <b>Upload mode:</b> {api_mode} (limit {limit_mb} MB)\n"
        f"• <b>Active downloads:</b> {runtime_state.active_downloads} / "
        f"{settings.max_concurrent_downloads}\n"
        f"• <b>Completed transfers:</b> {runtime_state.completed_transfers}\n"
        f"• <b>Failed transfers:</b> {runtime_state.failed_transfers}"
    )
