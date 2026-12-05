"""Telegram channel upload service with permission checks, size limits, and progress tracking."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

from aiogram import Bot
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import FSInputFile, Message

from app.services.downloader import DownloadedFile

logger = logging.getLogger(__name__)

UploadProgressCallback = Callable[[int, int], Awaitable[None]]

VIDEO_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".m4v", ".mov", ".mkv", ".avi", ".webm"})


def is_video_file(downloaded: DownloadedFile) -> bool:
    """Return True if the file should be uploaded as a streamable Telegram video."""
    if downloaded.mime_type.lower().startswith("video/"):
        return True
    return Path(downloaded.original_name).suffix.lower() in VIDEO_EXTENSIONS


class UploadError(Exception):
    """Base exception for Telegram channel upload failures."""


class ChannelPermissionError(UploadError):
    """Raised when the bot lacks admin/posting permissions in the target channel."""


class UploadFileTooLargeError(UploadError):
    """Raised when a file exceeds the active Telegram Bot API upload size limit."""


class ProgressFSInputFile(FSInputFile):
    """FSInputFile that invokes an async callback as chunks are read for upload."""

    def __init__(
        self,
        path: str | Path,
        filename: str | None = None,
        total_size: int = 0,
        on_progress: UploadProgressCallback | None = None,
    ) -> None:
        super().__init__(path=path, filename=filename)
        self._total_size = total_size
        self._on_progress = on_progress
        self._uploaded = 0

    async def read(self, bot: Bot) -> AsyncIterator[bytes]:
        self._uploaded = 0
        async for chunk in super().read(bot):
            self._uploaded += len(chunk)
            if self._on_progress is not None and self._total_size > 0:
                await self._on_progress(min(self._uploaded, self._total_size), self._total_size)
            yield chunk


class TelegramChannelUploader:
    """Uploads verified files to a configured Telegram channel or user chat."""

    def __init__(
        self,
        bot: Bot,
        channel_id: str | int | None,
        max_upload_bytes: int,
        uses_local_bot_api: bool = False,
        max_retries: int = 3,
        upload_timeout_seconds: int = 600,
    ) -> None:
        self._bot = bot
        self._channel_id = channel_id
        self._max_upload_bytes = max_upload_bytes
        self._uses_local_bot_api = uses_local_bot_api
        self._max_retries = max(1, max_retries)
        self._upload_timeout_seconds = max(60, upload_timeout_seconds)

    async def verify_channel_permissions(self) -> None:
        """Verify that the bot can access the target channel and post messages."""
        if self._channel_id is None:
            return
        try:
            chat = await self._bot.get_chat(self._channel_id)
            me = await self._bot.get_me()
            member = await self._bot.get_chat_member(self._channel_id, me.id)
        except (TelegramForbiddenError, TelegramBadRequest) as exc:
            raise ChannelPermissionError(
                f"Cannot access target channel {self._channel_id!r}: {exc.message}"
            ) from exc
        except TelegramAPIError as exc:
            raise UploadError(f"Failed to verify channel permissions: {exc}") from exc

        if member.status not in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}:
            raise ChannelPermissionError(
                f"Bot must be an administrator in channel {self._channel_id!r} "
                f"(current status: {member.status})."
            )

        if chat.type == ChatType.CHANNEL and member.status == ChatMemberStatus.ADMINISTRATOR:
            can_post = getattr(member, "can_post_messages", False)
            if not can_post:
                raise ChannelPermissionError(
                    f"Bot is an administrator in {self._channel_id!r} "
                    "but lacks 'Post Messages' permission."
                )

    async def upload_file(
        self,
        downloaded: DownloadedFile,
        caption: str | None = None,
        on_progress: UploadProgressCallback | None = None,
        chat_id: str | int | None = None,
    ) -> Message:
        """Upload a downloaded file as a document to the target chat or channel."""
        target_chat_id = chat_id if chat_id is not None else self._channel_id
        if target_chat_id is None:
            raise UploadError("No target chat_id or channel_id configured for upload.")
        if not downloaded.path.exists():
            raise UploadError(f"File to upload does not exist: {downloaded.original_name}")

        if downloaded.size > self._max_upload_bytes:
            limit_mb = self._max_upload_bytes / (1024 * 1024)
            hint = (
                ""
                if self._uses_local_bot_api
                else " Configure TELEGRAM_API_BASE_URL for a self-hosted Bot API server to upload up to 2000 MB."
            )
            raise UploadFileTooLargeError(
                f"{downloaded.original_name} ({downloaded.size / (1024 * 1024):.1f} MB) "
                f"exceeds the {limit_mb:.0f} MB Telegram upload limit.{hint}"
            )

        last_exc: Exception | None = None
        for attempt in range(self._max_retries):
            input_file = ProgressFSInputFile(
                path=downloaded.path,
                filename=downloaded.original_name,
                total_size=downloaded.size,
                on_progress=on_progress,
            )
            try:
                if is_video_file(downloaded):
                    return await self._bot.send_video(
                        chat_id=target_chat_id,
                        video=input_file,
                        caption=caption,
                        supports_streaming=True,
                        request_timeout=self._upload_timeout_seconds,
                    )
                return await self._bot.send_document(
                    chat_id=target_chat_id,
                    document=input_file,
                    caption=caption,
                    disable_content_type_detection=False,
                    request_timeout=self._upload_timeout_seconds,
                )
            except TelegramRetryAfter as exc:
                last_exc = exc
                if attempt < self._max_retries - 1:
                    await asyncio.sleep(exc.retry_after)
                    continue
                break
            except TelegramNetworkError as exc:
                last_exc = exc
                # Only retry if the connection failed before the payload was sent;
                # retrying after a read/request timeout can produce duplicate uploads.
                if "Cannot connect" in exc.message and attempt < self._max_retries - 1:
                    await asyncio.sleep(2**attempt)
                    continue
                break
            except TelegramServerError as exc:
                last_exc = exc
                if attempt < self._max_retries - 1:
                    await asyncio.sleep(2**attempt)
                    continue
                break
            except TelegramForbiddenError as exc:
                raise ChannelPermissionError(
                    f"Bot lacks permission to post in chat {target_chat_id!r}: {exc.message}"
                ) from exc
            except TelegramAPIError as exc:
                raise UploadError(f"Telegram upload failed: {exc}") from exc

        raise UploadError(
            f"Failed to upload {downloaded.original_name} after {self._max_retries} attempts: {last_exc}"
        )
