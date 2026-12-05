"""Telegram bot initialization, middleware, and entrypoint."""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendDocument, SendVideo, TelegramMethod
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.config import Settings, load_settings
from app.handlers import links, start, status
from app.handlers.status import BotRuntimeState
from app.services.downloader import FileDownloader
from app.services.mailru import MailRuClient
from app.services.telegram_uploader import TelegramChannelUploader

logger = logging.getLogger(__name__)


class AuthorizationMiddleware(BaseMiddleware):
    """Restricts bot access to Telegram user IDs listed in AUTHORIZED_USER_IDS."""

    def __init__(self, authorized_user_ids: frozenset[int]) -> None:
        self._authorized_user_ids = authorized_user_ids

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, (Message, CallbackQuery)):
            user = event.from_user
            user_id = user.id if user else None
            if user_id is None or user_id not in self._authorized_user_ids:
                logger.warning("Unauthorized access attempt from user_id=%s", user_id)
                if isinstance(event, CallbackQuery):
                    await event.answer("Access denied.", show_alert=True)
                else:
                    await event.answer(
                        "Access denied. You are not authorized to use this bot."
                    )
                return None
        return await handler(event, data)


class IPv4AiohttpSession(AiohttpSession):
    """AiohttpSession forced to IPv4 with retries on transient TelegramNetworkError."""

    def __init__(self, max_retries: int = 3, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._max_retries = max(1, max_retries)
        self._connector_init["family"] = socket.AF_INET
        self._connector_init["force_close"] = True

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[Any],
        timeout: int | None = None,
    ) -> Any:
        # Never retry media uploads at the session layer to avoid duplicate sends
        # if the server already received the payload before a timeout/disconnect.
        retries = 1 if isinstance(method, (SendDocument, SendVideo)) else self._max_retries
        for attempt in range(retries):
            try:
                return await super().make_request(bot, method, timeout=timeout)
            except TelegramNetworkError as exc:
                if attempt < retries - 1:
                    delay = 0.5 * (2**attempt)
                    logger.warning(
                        "Telegram API request %s failed (%s); retrying in %.1fs (%d/%d)",
                        type(method).__name__,
                        exc.message,
                        delay,
                        attempt + 1,
                        retries,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise


def create_bot(settings: Settings) -> Bot:
    """Create a configured aiogram Bot instance."""
    if settings.telegram_api_base_url:
        api_server = TelegramAPIServer.from_base(settings.telegram_api_base_url)
        session: AiohttpSession = IPv4AiohttpSession(api=api_server)
    else:
        session = IPv4AiohttpSession()

    return Bot(
        token=settings.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def create_dispatcher(
    settings: Settings,
    bot: Bot,
    runtime_state: BotRuntimeState | None = None,
    mailru_client: MailRuClient | None = None,
    downloader: FileDownloader | None = None,
    uploader: TelegramChannelUploader | None = None,
) -> Dispatcher:
    """Create and wire the aiogram Dispatcher with middleware, services, and routers."""
    dp = Dispatcher()
    state = runtime_state or BotRuntimeState()

    dp["settings"] = settings
    dp["runtime_state"] = state
    dp["mailru_client"] = mailru_client or MailRuClient(
        timeout_seconds=min(settings.download_timeout_seconds, 60),
        max_retries=settings.max_retries,
        max_folder_files=settings.max_folder_files,
        max_folder_depth=settings.max_folder_depth,
        folder_page_size=settings.folder_page_size,
    )
    dp["downloader"] = downloader or FileDownloader(
        download_dir=settings.download_dir,
        max_file_size_bytes=settings.effective_telegram_limit_bytes,
        max_concurrent_downloads=settings.max_concurrent_downloads,
        timeout_seconds=settings.download_timeout_seconds,
        max_retries=settings.max_retries,
    )
    dp["uploader"] = uploader or TelegramChannelUploader(
        bot=bot,
        channel_id=settings.channel_id,
        max_upload_bytes=settings.effective_telegram_limit_bytes,
        uses_local_bot_api=settings.uses_local_bot_api,
        max_retries=settings.max_retries,
        upload_timeout_seconds=max(settings.download_timeout_seconds, 600),
    )

    auth_middleware = AuthorizationMiddleware(settings.authorized_user_ids)
    dp.message.middleware(auth_middleware)
    dp.callback_query.middleware(auth_middleware)

    dp.include_router(start.router)
    dp.include_router(status.router)
    dp.include_router(links.router)
    return dp


def configure_logging(level: str) -> None:
    """Configure application logging without leaking sensitive tokens."""
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


async def main() -> None:
    """Application entrypoint."""
    settings = load_settings()
    configure_logging(settings.log_level)

    if not settings.authorized_user_ids:
        logger.warning(
            "AUTHORIZED_USER_IDS is empty; all incoming user messages will be rejected."
        )

    settings.download_dir.mkdir(parents=True, exist_ok=True)

    bot = create_bot(settings)
    dp = create_dispatcher(settings, bot=bot)
    mailru_client: MailRuClient = dp["mailru_client"]
    downloader: FileDownloader = dp["downloader"]

    logger.info("Starting Cloud Mail.ru -> Telegram bot (channel=%s)", settings.channel_id)
    try:
        await dp.start_polling(bot)
    finally:
        await mailru_client.close()
        await downloader.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
