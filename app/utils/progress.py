"""Throttled Telegram message progress reporting helpers."""

from __future__ import annotations

import html
import time

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import Message


def format_bytes(size: int) -> str:
    """Format byte count into a human-readable string."""
    if size < 1024:
        return f"{size} B"
    units = ("KB", "MB", "GB", "TB")
    value = float(size)
    for unit in units:
        value /= 1024.0
        if value < 1024.0 or unit == units[-1]:
            return f"{value:.1f} {unit}"
    return f"{size} B"


def render_progress_bar(done: int, total: int | None, width: int = 12) -> str:
    """Render an ASCII progress bar with percentage."""
    if total is None or total <= 0:
        return f"[{'░' * width}] {format_bytes(done)}"
    ratio = min(max(done / total, 0.0), 1.0)
    filled = int(round(ratio * width))
    bar = "█" * filled + "░" * (width - filled)
    percent = int(ratio * 100)
    return f"[{bar}] {percent}% ({format_bytes(done)} / {format_bytes(total)})"


class ProgressReporter:
    """Edits a Telegram status message with rate-limited progress updates."""

    def __init__(self, message: Message, min_interval_seconds: float = 1.5) -> None:
        self._message = message
        self._min_interval = min_interval_seconds
        self._last_update = 0.0
        self._last_text = ""
        self._last_stage = ""

    async def update(self, text: str, *, force: bool = False) -> None:
        """Update the status message if enough time has elapsed or force=True."""
        now = time.monotonic()
        if not force and (now - self._last_update) < self._min_interval:
            return
        if text == self._last_text:
            return

        self._last_update = now
        self._last_text = text
        try:
            await self._message.edit_text(text)
        except TelegramBadRequest:
            # Ignore "message is not modified" or deleted message errors
            pass
        except TelegramRetryAfter as exc:
            self._last_update = now + exc.retry_after
        except TelegramAPIError:
            pass

    async def report_stage(
        self,
        stage: str,
        filename: str,
        done: int,
        total: int | None,
    ) -> None:
        """Format and send a download/upload progress update."""
        safe_name = html.escape(filename)
        bar = render_progress_bar(done, total)
        stage_changed = stage != self._last_stage
        self._last_stage = stage
        force = stage_changed or (total is not None and done >= total)
        await self.update(
            f"<b>{html.escape(stage)}</b>\n"
            f"<code>{safe_name}</code>\n"
            f"<code>{bar}</code>",
            force=force,
        )
