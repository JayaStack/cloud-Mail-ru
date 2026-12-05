"""Handlers for /start and /help commands."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from app.config import Settings

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, settings: Settings) -> None:
    """Handle the /start command with a welcome message."""
    limit_mb = settings.effective_telegram_limit_bytes // (1024 * 1024)
    await message.answer(
        "<b>Cloud Mail.ru → Telegram Forwarder</b>\n\n"
        "Send me a public <code>cloud.mail.ru/public/...</code> link and I will:\n"
        "1. Inspect the file or folder metadata\n"
        "2. Download the file(s) with progress updates\n"
        "3. Verify integrity and forward them to the configured Telegram channel\n\n"
        f"<b>Max file size:</b> {limit_mb} MB\n"
        "Use /help for usage instructions or /status to check bot health."
    )


@router.message(Command("help"))
async def cmd_help(message: Message, settings: Settings) -> None:
    """Handle the /help command with usage instructions."""
    limit_mb = settings.effective_telegram_limit_bytes // (1024 * 1024)
    api_mode = "Self-hosted Bot API" if settings.uses_local_bot_api else "Official Telegram Bot API"
    await message.answer(
        "<b>How to use this bot</b>\n\n"
        "• Paste one or more public Cloud Mail.ru links in a message, e.g.:\n"
        "  <code>https://cloud.mail.ru/public/XXXX/YYYYYYYYY</code>\n"
        "• Public shared files and public shared folders are supported.\n"
        "• Password-protected or private links are <b>not</b> supported.\n\n"
        "<b>Limits &amp; Configuration</b>\n"
        f"• Upload mode: {api_mode}\n"
        f"• Max file size: {limit_mb} MB\n"
        f"• Max concurrent downloads: {settings.max_concurrent_downloads}\n\n"
        "<b>Commands</b>\n"
        "/start — Welcome message\n"
        "/help — Show this help message\n"
        "/status — Show current bot status and active tasks\n"
        "/cancel — Cancel active download/upload tasks"
    )
