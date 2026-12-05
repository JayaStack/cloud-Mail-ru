"""Handlers for detecting, cancelling, and forwarding Cloud Mail.ru public links."""

from __future__ import annotations

import asyncio
import html
import logging
import re
import uuid

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.config import Settings
from app.handlers.status import BotRuntimeState
from app.services.downloader import (
    DownloadedFile,
    DownloadError,
    FileDownloader,
    FileIntegrityError,
    FileTooLargeError,
)
from app.services.mailru import (
    LinkAccessDeniedError,
    LinkNotFoundError,
    MailRuClient,
    MailRuError,
    MailRuFileMetadata,
)
from app.services.telegram_uploader import (
    ChannelPermissionError,
    TelegramChannelUploader,
    UploadError,
    UploadFileTooLargeError,
)
from app.utils.progress import ProgressReporter, format_bytes
from app.utils.validators import extract_cloud_mailru_urls

logger = logging.getLogger(__name__)

router = Router(name="links")

_GENERIC_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def build_cancel_keyboard(job_id: str) -> InlineKeyboardMarkup:
    """Build an inline keyboard with a Cancel button for an active transfer."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Cancel", callback_data=f"cancel:{job_id}")]
        ]
    )


def _format_metadata_preview(
    root_name: str,
    is_folder: bool,
    files: list[MailRuFileMetadata],
) -> str:
    if not is_folder and len(files) == 1:
        f = files[0]
        return (
            "<b>File Metadata Preview</b>\n"
            f"• <b>Name:</b> <code>{html.escape(f.name)}</code>\n"
            f"• <b>Size:</b> {format_bytes(f.size)}\n"
            f"• <b>Type:</b> <code>{html.escape(f.mime_type)}</code>"
        )

    total_size = sum(f.size for f in files)
    preview_lines = [
        f"<b>Folder Metadata Preview:</b> <code>{html.escape(root_name)}</code>",
        f"• <b>Files:</b> {len(files)} ({format_bytes(total_size)} total)",
    ]
    for item in files[:5]:
        preview_lines.append(
            f"  – <code>{html.escape(item.name)}</code> ({format_bytes(item.size)})"
        )
    if len(files) > 5:
        preview_lines.append(f"  … and {len(files) - 5} more file(s)")
    return "\n".join(preview_lines)


async def _process_single_file(
    file_meta: MailRuFileMetadata,
    user_chat_id: int,
    settings: Settings,
    runtime_state: BotRuntimeState,
    downloader: FileDownloader,
    uploader: TelegramChannelUploader,
    reporter: ProgressReporter,
) -> None:
    """Download, verify, upload, and clean up a single file."""
    if file_meta.size > settings.effective_telegram_limit_bytes:
        limit_mb = settings.effective_telegram_limit_bytes // (1024 * 1024)
        raise FileTooLargeError(
            f"{file_meta.name} ({format_bytes(file_meta.size)}) exceeds the {limit_mb} MB limit."
        )

    downloaded: DownloadedFile | None = None
    runtime_state.active_downloads += 1
    try:
        await reporter.report_stage("Downloading", file_meta.name, 0, file_meta.size or None)
        downloaded = await downloader.download(
            file_meta,
            on_progress=lambda done, total: reporter.report_stage(
                "Downloading", file_meta.name, done, total
            ),
        )

        caption = (
            f"<b>{html.escape(downloaded.original_name)}</b>\n"
            f"Size: {format_bytes(downloaded.size)}"
        )

        if settings.send_to_chat:
            await reporter.report_stage("Sending to chat", downloaded.original_name, 0, downloaded.size)
            await uploader.upload_file(
                downloaded,
                caption=caption,
                on_progress=lambda done, total: reporter.report_stage(
                    "Sending to chat", downloaded.original_name, done, total
                ),
                chat_id=user_chat_id,
            )

        if settings.channel_id is not None:
            await reporter.report_stage("Uploading to channel", downloaded.original_name, 0, downloaded.size)
            await uploader.upload_file(
                downloaded,
                caption=caption,
                on_progress=lambda done, total: reporter.report_stage(
                    "Uploading to channel", downloaded.original_name, done, total
                ),
            )
    finally:
        runtime_state.active_downloads = max(0, runtime_state.active_downloads - 1)
        if downloaded is not None:
            downloader.cleanup_file(downloaded.path)


async def process_share_url(
    message: Message,
    url: str,
    settings: Settings,
    runtime_state: BotRuntimeState,
    mailru_client: MailRuClient,
    downloader: FileDownloader,
    uploader: TelegramChannelUploader,
    job_id: str | None = None,
) -> None:
    """Resolve, download, and forward all files for a single Cloud Mail.ru public URL."""
    if url in runtime_state.in_flight_urls:
        await message.answer(
            f"Already processing this link:\n<code>{html.escape(url)}</code>"
        )
        return

    active_job_id = job_id or uuid.uuid4().hex[:8]
    cancel_markup = build_cancel_keyboard(active_job_id)

    runtime_state.in_flight_urls.add(url)
    status_msg = await message.answer(
        "Resolving Cloud Mail.ru link...",
        reply_markup=cancel_markup,
    )
    reporter = ProgressReporter(status_msg, reply_markup=cancel_markup)
    active_reporter = reporter

    try:
        resolved = await mailru_client.resolve(url)
        preview = _format_metadata_preview(
            resolved.root_name, resolved.is_folder, resolved.files
        )
        await reporter.update(preview, force=True)

        if settings.channel_id is not None:
            await uploader.verify_channel_permissions()

        succeeded: list[str] = []
        failed: list[str] = []
        total_files = len(resolved.files)

        for idx, file_meta in enumerate(resolved.files, start=1):
            if idx == 1:
                file_reporter = reporter
            else:
                next_msg = await message.answer(
                    f"Preparing file {idx}/{total_files}: <code>{html.escape(file_meta.name)}</code>",
                    reply_markup=cancel_markup,
                )
                file_reporter = ProgressReporter(next_msg, reply_markup=cancel_markup)

            active_reporter = file_reporter
            try:
                await _process_single_file(
                    file_meta=file_meta,
                    user_chat_id=message.chat.id,
                    settings=settings,
                    runtime_state=runtime_state,
                    downloader=downloader,
                    uploader=uploader,
                    reporter=file_reporter,
                )
                runtime_state.completed_transfers += 1
                succeeded.append(file_meta.name)
                if total_files > 1:
                    await file_reporter.update(
                        f"✅ <b>Sent ({idx}/{total_files}):</b> <code>{html.escape(file_meta.name)}</code>",
                        force=True,
                        clear_markup=True,
                    )
            except (
                FileTooLargeError,
                FileIntegrityError,
                UploadFileTooLargeError,
                DownloadError,
                UploadError,
            ) as exc:
                runtime_state.failed_transfers += 1
                failed.append(f"{file_meta.name}: {exc}")
                logger.warning("Failed processing file %s (%d/%d): %s", file_meta.name, idx, total_files, exc)
                if total_files > 1:
                    await file_reporter.update(
                        f"❌ <b>Failed ({idx}/{total_files}):</b> {html.escape(f'{file_meta.name}: {exc}')}",
                        force=True,
                        clear_markup=True,
                    )

        targets: list[str] = []
        if settings.send_to_chat:
            targets.append("bot chat")
        if settings.channel_id is not None:
            targets.append("channel")
        target_label = " and ".join(targets) if targets else "destination"

        summary_parts: list[str] = []
        if succeeded:
            summary_parts.append(
                f"<b>Sent {len(succeeded)} file(s) to {target_label}:</b>\n"
                + "\n".join(f"✅ <code>{html.escape(name)}</code>" for name in succeeded)
            )
        if failed:
            summary_parts.append(
                f"<b>Failed {len(failed)} file(s):</b>\n"
                + "\n".join(f"❌ {html.escape(err)}" for err in failed)
            )

        summary_text = "\n\n".join(summary_parts)
        if total_files > 1:
            await message.answer(summary_text)
        else:
            await reporter.update(summary_text, force=True, clear_markup=True)

    except asyncio.CancelledError:
        logger.info("Transfer cancelled by user (job_id=%s, url=%s)", active_job_id, url)
        await active_reporter.update(
            "🛑 <b>Download/upload cancelled by user.</b>",
            force=True,
            clear_markup=True,
        )
    except LinkNotFoundError as exc:
        runtime_state.failed_transfers += 1
        await active_reporter.update(
            f"❌ <b>Link unavailable:</b> {html.escape(str(exc))}",
            force=True,
            clear_markup=True,
        )
    except LinkAccessDeniedError as exc:
        runtime_state.failed_transfers += 1
        await active_reporter.update(
            f"🔒 <b>Access denied:</b> {html.escape(str(exc))}",
            force=True,
            clear_markup=True,
        )
    except ChannelPermissionError as exc:
        runtime_state.failed_transfers += 1
        await active_reporter.update(
            f"⚠️ <b>Channel permission error:</b> {html.escape(str(exc))}",
            force=True,
            clear_markup=True,
        )
    except MailRuError as exc:
        runtime_state.failed_transfers += 1
        await active_reporter.update(
            f"❌ <b>Invalid or unsupported link:</b> {html.escape(str(exc))}",
            force=True,
            clear_markup=True,
        )
    except Exception as exc:
        runtime_state.failed_transfers += 1
        logger.exception("Unexpected error processing %s", url)
        await active_reporter.update(
            f"❌ <b>Unexpected error:</b> {html.escape(type(exc).__name__)}",
            force=True,
            clear_markup=True,
        )
    finally:
        runtime_state.in_flight_urls.discard(url)


async def _run_tracked_job(
    job_id: str,
    runtime_state: BotRuntimeState,
    **kwargs: object,
) -> None:
    """Run process_share_url and remove task tracking on completion or cancellation."""
    try:
        await process_share_url(job_id=job_id, runtime_state=runtime_state, **kwargs)  # type: ignore[arg-type]
    finally:
        runtime_state.active_tasks.pop(job_id, None)
        runtime_state.task_chats.pop(job_id, None)


@router.callback_query(F.data.startswith("cancel:"))
async def handle_cancel_callback(
    callback: CallbackQuery,
    runtime_state: BotRuntimeState,
) -> None:
    """Cancel a specific active transfer when the user clicks the Cancel button."""
    data = callback.data or ""
    job_id = data.split(":", 1)[1] if ":" in data else ""
    task = runtime_state.active_tasks.get(job_id)

    if task is None or task.done():
        await callback.answer("This task is already finished or cancelled.")
        return

    task.cancel()
    await callback.answer("Cancelling download/upload...")


@router.message(Command("cancel"))
async def cmd_cancel(
    message: Message,
    runtime_state: BotRuntimeState,
) -> None:
    """Cancel all active download/upload tasks in the current chat."""
    chat_id = message.chat.id
    matching_ids = [
        job_id
        for job_id, task_chat_id in runtime_state.task_chats.items()
        if task_chat_id == chat_id
    ]
    cancelled_count = 0
    for job_id in matching_ids:
        task = runtime_state.active_tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            cancelled_count += 1

    if cancelled_count == 0:
        await message.answer("No active downloads or uploads to cancel.")
    else:
        await message.answer(f"Cancelling {cancelled_count} active task(s)...")


@router.message(F.text & ~F.text.startswith("/"))
async def handle_text_links(
    message: Message,
    settings: Settings,
    runtime_state: BotRuntimeState,
    mailru_client: MailRuClient,
    downloader: FileDownloader,
    uploader: TelegramChannelUploader,
) -> None:
    """Detect Cloud Mail.ru links in user messages and schedule background tasks."""
    text = message.text or ""
    urls = extract_cloud_mailru_urls(text)

    if not urls:
        if _GENERIC_URL_RE.search(text):
            await message.answer(
                "Unsupported domain or link format.\n"
                "Please send a valid public <code>https://cloud.mail.ru/public/...</code> link."
            )
        else:
            await message.answer(
                "Send a public <code>https://cloud.mail.ru/public/...</code> link to forward files, "
                "or use /help for instructions."
            )
        return

    for url in urls:
        job_id = uuid.uuid4().hex[:8]
        task = asyncio.create_task(
            _run_tracked_job(
                job_id=job_id,
                runtime_state=runtime_state,
                message=message,
                url=url,
                settings=settings,
                mailru_client=mailru_client,
                downloader=downloader,
                uploader=uploader,
            )
        )
        runtime_state.active_tasks[job_id] = task
        runtime_state.task_chats[job_id] = message.chat.id
