"""Tests for Telegram channel upload service."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError
from aiogram.methods import SendDocument

from app.services.downloader import DownloadedFile
from app.services.telegram_uploader import (
    ChannelPermissionError,
    TelegramChannelUploader,
    UploadFileTooLargeError,
)


def _make_downloaded(tmp_path: Path, name: str = "report.pdf", data: bytes = b"pdf-data") -> DownloadedFile:
    file_path = tmp_path / f"tmp_{name}"
    file_path.write_bytes(data)
    return DownloadedFile(
        path=file_path,
        original_name=name,
        size=len(data),
        mime_type="application/pdf",
        sha256="deadbeef",
    )


async def test_verify_channel_permissions_success() -> None:
    bot = AsyncMock()
    bot.get_chat.return_value = SimpleNamespace(type=ChatType.CHANNEL)
    bot.get_me.return_value = SimpleNamespace(id=42)
    bot.get_chat_member.return_value = SimpleNamespace(
        status=ChatMemberStatus.ADMINISTRATOR,
        can_post_messages=True,
    )

    uploader = TelegramChannelUploader(
        bot=bot,
        channel_id=-100123,
        max_upload_bytes=50 * 1024 * 1024,
    )
    await uploader.verify_channel_permissions()


async def test_verify_channel_permissions_missing_post_right() -> None:
    bot = AsyncMock()
    bot.get_chat.return_value = SimpleNamespace(type=ChatType.CHANNEL)
    bot.get_me.return_value = SimpleNamespace(id=42)
    bot.get_chat_member.return_value = SimpleNamespace(
        status=ChatMemberStatus.ADMINISTRATOR,
        can_post_messages=False,
    )

    uploader = TelegramChannelUploader(
        bot=bot,
        channel_id=-100123,
        max_upload_bytes=50 * 1024 * 1024,
    )
    with pytest.raises(ChannelPermissionError, match="Post Messages"):
        await uploader.verify_channel_permissions()


async def test_upload_file_preserves_original_filename(tmp_path: Path) -> None:
    bot = AsyncMock()
    sent_msg = SimpleNamespace(message_id=99)
    bot.send_document.return_value = sent_msg

    downloaded = _make_downloaded(tmp_path, name="My Report (2026).pdf", data=b"123456")
    uploader = TelegramChannelUploader(
        bot=bot,
        channel_id=-100123,
        max_upload_bytes=50 * 1024 * 1024,
    )

    result = await uploader.upload_file(downloaded, caption="Test")
    assert result is sent_msg
    kwargs = bot.send_document.call_args.kwargs
    assert kwargs["chat_id"] == -100123
    assert kwargs["document"].filename == "My Report (2026).pdf"


async def test_upload_file_rejects_oversized_file(tmp_path: Path) -> None:
    bot = AsyncMock()
    downloaded = _make_downloaded(tmp_path, name="huge.iso", data=b"0" * 200)
    uploader = TelegramChannelUploader(
        bot=bot,
        channel_id=-100123,
        max_upload_bytes=100,
        uses_local_bot_api=False,
    )
    with pytest.raises(UploadFileTooLargeError, match="TELEGRAM_API_BASE_URL"):
        await uploader.upload_file(downloaded)
    bot.send_document.assert_not_awaited()


async def test_upload_video_uses_send_video_streaming(tmp_path: Path) -> None:
    bot = AsyncMock()
    sent_msg = SimpleNamespace(message_id=101)
    bot.send_video.return_value = sent_msg

    file_path = tmp_path / "tmp_clip.mp4"
    file_path.write_bytes(b"video-bytes")
    downloaded = DownloadedFile(
        path=file_path,
        original_name="clip.mp4",
        size=11,
        mime_type="video/mp4",
        sha256="deadbeef",
    )
    uploader = TelegramChannelUploader(
        bot=bot,
        channel_id=-100123,
        max_upload_bytes=50 * 1024 * 1024,
    )

    result = await uploader.upload_file(downloaded, caption="Video")
    assert result is sent_msg
    bot.send_video.assert_awaited_once()
    bot.send_document.assert_not_awaited()
    kwargs = bot.send_video.call_args.kwargs
    assert kwargs["supports_streaming"] is True
    assert kwargs["video"].filename == "clip.mp4"


async def test_upload_file_retries_on_connect_error_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    async def fast_sleep(_sec: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)

    bot = AsyncMock()
    sent_msg = SimpleNamespace(message_id=77)
    bot.send_document.side_effect = [
        TelegramNetworkError(
            method=SendDocument(chat_id=-100123, document="x"),
            message="Cannot connect to host 127.0.0.1:8081",
        ),
        sent_msg,
    ]

    downloaded = _make_downloaded(tmp_path)
    uploader = TelegramChannelUploader(
        bot=bot,
        channel_id=-100123,
        max_upload_bytes=1024,
        max_retries=2,
    )
    result = await uploader.upload_file(downloaded)
    assert result is sent_msg
    assert bot.send_document.await_count == 2


async def test_upload_file_does_not_retry_on_timeout_to_avoid_duplicates(
    tmp_path: Path,
) -> None:
    from app.services.telegram_uploader import UploadError

    bot = AsyncMock()
    bot.send_document.side_effect = TelegramNetworkError(
        method=SendDocument(chat_id=-100123, document="x"),
        message="Request timeout error",
    )

    downloaded = _make_downloaded(tmp_path)
    uploader = TelegramChannelUploader(
        bot=bot,
        channel_id=-100123,
        max_upload_bytes=1024,
        max_retries=3,
    )
    with pytest.raises(UploadError):
        await uploader.upload_file(downloaded)
    assert bot.send_document.await_count == 1


async def test_upload_file_forbidden_raises_permission_error(tmp_path: Path) -> None:
    bot = AsyncMock()
    bot.send_document.side_effect = TelegramForbiddenError(
        method=SendDocument(chat_id=-100123, document="x"),
        message="Forbidden: bot is not a member of the channel chat",
    )

    downloaded = _make_downloaded(tmp_path)
    uploader = TelegramChannelUploader(
        bot=bot,
        channel_id=-100123,
        max_upload_bytes=1024,
    )
    with pytest.raises(ChannelPermissionError):
        await uploader.upload_file(downloaded)
