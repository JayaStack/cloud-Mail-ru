"""Tests for link detection, progress reporting, and end-to-end handler flow."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.types import Message

from app.config import Settings
from app.handlers.links import handle_text_links, process_share_url
from app.handlers.status import BotRuntimeState
from app.services.downloader import DownloadedFile
from app.services.mailru import (
    LinkAccessDeniedError,
    LinkNotFoundError,
    MailRuFileMetadata,
    ResolvedShare,
)
from app.utils.progress import ProgressReporter, format_bytes, render_progress_bar


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        bot_token="123:ABC",
        channel_id=-100123456,
        authorized_user_ids=frozenset({1}),
        download_dir=tmp_path,
    )


def _make_message(text: str) -> AsyncMock:
    msg = AsyncMock(spec=Message)
    msg.text = text
    msg.chat = SimpleNamespace(id=5555)
    status_msg = AsyncMock(spec=Message)
    status_msg.edit_text = AsyncMock()
    msg.answer = AsyncMock(return_value=status_msg)
    return msg


def test_format_bytes_and_progress_bar() -> None:
    assert format_bytes(512) == "512 B"
    assert format_bytes(2048) == "2.0 KB"
    bar = render_progress_bar(50, 100, width=10)
    assert "50%" in bar
    assert "█████░░░░░" in bar


async def test_progress_reporter_throttles_updates() -> None:
    status_msg = AsyncMock(spec=Message)
    status_msg.edit_text = AsyncMock()
    reporter = ProgressReporter(status_msg, min_interval_seconds=60.0)

    await reporter.update("step 1", force=True)
    await reporter.update("step 2", force=False)  # throttled
    await reporter.update("step 3", force=True)

    assert status_msg.edit_text.await_count == 2


async def test_progress_reporter_forces_update_on_stage_change() -> None:
    status_msg = AsyncMock(spec=Message)
    status_msg.edit_text = AsyncMock()
    reporter = ProgressReporter(status_msg, min_interval_seconds=60.0)

    await reporter.report_stage("Downloading", "video.mp4", 100, 100)
    await reporter.report_stage("Sending to chat", "video.mp4", 0, 100)
    await reporter.report_stage("Sending to chat", "video.mp4", 50, 100)  # throttled
    await reporter.report_stage("Sending to chat", "video.mp4", 100, 100)

    assert status_msg.edit_text.await_count == 3
    assert "Sending to chat" in status_msg.edit_text.call_args_list[1].args[0]


async def test_handle_text_links_rejects_non_mailru_url(tmp_path: Path) -> None:
    msg = _make_message("https://drive.google.com/file/d/12345/view")
    await handle_text_links(
        message=msg,
        settings=_make_settings(tmp_path),
        runtime_state=BotRuntimeState(),
        mailru_client=AsyncMock(),
        downloader=AsyncMock(),
        uploader=AsyncMock(),
    )
    assert "Unsupported domain" in msg.answer.call_args.args[0]


async def test_process_share_url_prevents_duplicate_in_flight(tmp_path: Path) -> None:
    url = "https://cloud.mail.ru/public/ABCD/1234"
    state = BotRuntimeState(in_flight_urls={url})
    msg = _make_message(url)

    await process_share_url(
        message=msg,
        url=url,
        settings=_make_settings(tmp_path),
        runtime_state=state,
        mailru_client=AsyncMock(),
        downloader=AsyncMock(),
        uploader=AsyncMock(),
    )
    assert "Already processing" in msg.answer.call_args.args[0]


async def test_process_share_url_end_to_end_success_and_cleanup(tmp_path: Path) -> None:
    url = "https://cloud.mail.ru/public/ABCD/1234"
    temp_file = tmp_path / "dl_sample.pdf"
    temp_file.write_bytes(b"pdf-bytes")

    file_meta = MailRuFileMetadata(
        name="sample.pdf",
        size=9,
        mime_type="application/pdf",
        weblink="ABCD/1234",
        download_url="https://cloclo66.cloud.mail.ru/public/tok/g/no/ABCD/1234",
        public_url=url,
    )

    mailru_client = AsyncMock()
    mailru_client.resolve.return_value = ResolvedShare(
        is_folder=False, root_name="sample.pdf", files=[file_meta]
    )

    downloader = AsyncMock()
    downloader.download.return_value = DownloadedFile(
        path=temp_file,
        original_name="sample.pdf",
        size=9,
        mime_type="application/pdf",
        sha256="abc",
    )
    downloader.cleanup_file = lambda p: p.unlink(missing_ok=True)

    uploader = AsyncMock()
    uploader.verify_channel_permissions.return_value = None
    uploader.upload_file.return_value = SimpleNamespace(message_id=1)

    state = BotRuntimeState()
    msg = _make_message(url)

    await process_share_url(
        message=msg,
        url=url,
        settings=_make_settings(tmp_path),
        runtime_state=state,
        mailru_client=mailru_client,
        downloader=downloader,
        uploader=uploader,
    )

    assert state.completed_transfers == 1
    assert state.failed_transfers == 0
    assert state.active_downloads == 0
    assert url not in state.in_flight_urls
    assert not temp_file.exists()
    assert uploader.upload_file.await_count == 2
    assert uploader.upload_file.call_args_list[0].kwargs["chat_id"] == 5555
    status_msg = msg.answer.return_value
    final_text = status_msg.edit_text.call_args_list[-1].args[0]
    assert "Sent 1 file(s) to bot chat and channel" in final_text


async def test_process_share_url_handles_expired_and_private_links(tmp_path: Path) -> None:
    for exc, expected_text in [
        (LinkNotFoundError("expired"), "Link unavailable"),
        (LinkAccessDeniedError("password"), "Access denied"),
    ]:
        url = "https://cloud.mail.ru/public/BAD/1234"
        mailru_client = AsyncMock()
        mailru_client.resolve.side_effect = exc
        state = BotRuntimeState()
        msg = _make_message(url)

        await process_share_url(
            message=msg,
            url=url,
            settings=_make_settings(tmp_path),
            runtime_state=state,
            mailru_client=mailru_client,
            downloader=AsyncMock(),
            uploader=AsyncMock(),
        )

        assert state.failed_transfers == 1
        final_text = msg.answer.return_value.edit_text.call_args_list[-1].args[0]
        assert expected_text in final_text


async def test_process_share_url_multiple_files_sends_new_progress_message_per_file(
    tmp_path: Path,
) -> None:
    url = "https://cloud.mail.ru/public/FOLD/MULTI"
    files = [
        MailRuFileMetadata(
            name=f"vid{i}.mp4",
            size=5,
            mime_type="video/mp4",
            weblink=f"FOLD/MULTI/vid{i}.mp4",
            download_url=f"https://cloclo66.cloud.mail.ru/public/tok/g/no/FOLD/MULTI/vid{i}.mp4",
            public_url=url,
        )
        for i in (1, 2)
    ]

    mailru_client = AsyncMock()
    mailru_client.resolve.return_value = ResolvedShare(
        is_folder=True, root_name="Videos", files=files
    )

    def _fake_download(meta: MailRuFileMetadata, on_progress: object = None) -> DownloadedFile:
        p = tmp_path / meta.name
        p.write_bytes(b"12345")
        return DownloadedFile(
            path=p, original_name=meta.name, size=5, mime_type="video/mp4", sha256="abc"
        )

    downloader = AsyncMock()
    downloader.download.side_effect = _fake_download
    downloader.cleanup_file = lambda p: p.unlink(missing_ok=True)

    uploader = AsyncMock()
    uploader.verify_channel_permissions.return_value = None
    uploader.upload_file.return_value = SimpleNamespace(message_id=1)

    status_msgs = [AsyncMock(spec=Message) for _ in range(3)]
    for m in status_msgs:
        m.edit_text = AsyncMock()

    msg = AsyncMock(spec=Message)
    msg.text = url
    msg.chat = SimpleNamespace(id=5555)
    msg.answer = AsyncMock(side_effect=status_msgs)

    state = BotRuntimeState()
    await process_share_url(
        message=msg,
        url=url,
        settings=_make_settings(tmp_path),
        runtime_state=state,
        mailru_client=mailru_client,
        downloader=downloader,
        uploader=uploader,
    )

    assert state.completed_transfers == 2
    # 1st answer: initial resolving msg, 2nd answer: file 2 progress msg, 3rd answer: final summary
    assert msg.answer.await_count == 3
    assert "Preparing file 2/2" in msg.answer.call_args_list[1].args[0]
    assert "Sent 2 file(s)" in msg.answer.call_args_list[2].args[0]


async def test_cancel_callback_and_command_stop_active_task(tmp_path: Path) -> None:
    import asyncio
    from aiogram.types import CallbackQuery
    from app.handlers.links import cmd_cancel, handle_cancel_callback

    url = "https://cloud.mail.ru/public/ABCD/SLOW"
    state = BotRuntimeState()
    msg = _make_message(url)

    started = asyncio.Event()

    async def slow_resolve(_url: str) -> ResolvedShare:
        started.set()
        await asyncio.sleep(10)
        raise AssertionError("Should have been cancelled")

    mailru_client = AsyncMock()
    mailru_client.resolve.side_effect = slow_resolve

    task = asyncio.create_task(
        process_share_url(
            message=msg,
            url=url,
            settings=_make_settings(tmp_path),
            runtime_state=state,
            mailru_client=mailru_client,
            downloader=AsyncMock(),
            uploader=AsyncMock(),
            job_id="job123",
        )
    )
    state.active_tasks["job123"] = task
    state.task_chats["job123"] = msg.chat.id

    await started.wait()

    cb = AsyncMock(spec=CallbackQuery)
    cb.data = "cancel:job123"
    cb.answer = AsyncMock()
    await handle_cancel_callback(cb, state)
    cb.answer.assert_awaited_with("Cancelling download/upload...")

    await task
    assert url not in state.in_flight_urls
    final_text = msg.answer.return_value.edit_text.call_args_list[-1].args[0]
    assert "cancelled by user" in final_text.lower()

    # Also verify /cancel when no active tasks exist
    cancel_msg = _make_message("/cancel")
    await cmd_cancel(cancel_msg, state)
    assert "No active downloads" in cancel_msg.answer.call_args.args[0]
