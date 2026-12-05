"""Centralized configuration management loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

OFFICIAL_TELEGRAM_MAX_MB = 50
LOCAL_TELEGRAM_MAX_MB = 2000


@dataclass(frozen=True, slots=True)
class Settings:
    """Application settings loaded from environment variables."""

    bot_token: str
    channel_id: str | int | None = None
    authorized_user_ids: frozenset[int] = frozenset()
    send_to_chat: bool = True
    max_file_size_mb: int = OFFICIAL_TELEGRAM_MAX_MB
    max_concurrent_downloads: int = 2
    max_folder_files: int = 500
    max_folder_depth: int = 3
    folder_page_size: int = 500
    download_dir: Path = Path("downloads")
    telegram_api_base_url: str | None = None
    download_timeout_seconds: int = 300
    max_retries: int = 3
    log_level: str = "INFO"

    @property
    def max_file_size_bytes(self) -> int:
        """Return the configured maximum file size in bytes."""
        return self.max_file_size_mb * 1024 * 1024

    @property
    def uses_local_bot_api(self) -> bool:
        """Return True if a custom/self-hosted Telegram Bot API server is configured."""
        return bool(self.telegram_api_base_url)

    @property
    def effective_telegram_limit_bytes(self) -> int:
        """Return the Telegram Bot API upload limit based on server configuration."""
        limit_mb = LOCAL_TELEGRAM_MAX_MB if self.uses_local_bot_api else OFFICIAL_TELEGRAM_MAX_MB
        return min(self.max_file_size_mb, limit_mb) * 1024 * 1024


def _parse_channel_id(raw: str) -> str | int | None:
    value = raw.strip()
    if not value:
        return None
    if value.startswith("@"):
        return value
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(
            "CHANNEL_ID must be a numeric chat ID (e.g. -1001234567890) or @username"
        ) from exc


def _parse_bool(raw: str, default: bool) -> bool:
    value = raw.strip().lower()
    if not value:
        return default
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean value: {raw!r}")


def _parse_authorized_users(raw: str) -> frozenset[int]:
    if not raw.strip():
        return frozenset()
    user_ids: set[int] = set()
    for item in raw.split(","):
        cleaned = item.strip()
        if not cleaned:
            continue
        try:
            uid = int(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid user ID in AUTHORIZED_USER_IDS: {cleaned!r}") from exc
        if uid <= 0:
            raise ValueError(f"Telegram user IDs must be positive integers, got {uid}")
        user_ids.add(uid)
    return frozenset(user_ids)


def _parse_positive_int(name: str, raw: str, default: int) -> int:
    value = raw.strip()
    if not value:
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be greater than 0, got {parsed}")
    return parsed


def _parse_non_negative_int(name: str, raw: str, default: int) -> int:
    value = raw.strip()
    if not value:
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if parsed < 0:
        raise ValueError(f"{name} must be 0 or greater, got {parsed}")
    return parsed


def load_settings(env_file: str | Path | None = None) -> Settings:
    """Load and validate application settings from environment variables."""
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=True)
    else:
        load_dotenv(override=False)

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if not bot_token:
        raise ValueError("BOT_TOKEN is required and must not be empty")

    channel_id = _parse_channel_id(os.getenv("CHANNEL_ID", ""))
    send_to_chat = _parse_bool(os.getenv("SEND_TO_CHAT", ""), default=True)
    if channel_id is None and not send_to_chat:
        raise ValueError("At least one of CHANNEL_ID or SEND_TO_CHAT=true must be configured")

    authorized_user_ids = _parse_authorized_users(os.getenv("AUTHORIZED_USER_IDS", ""))

    max_file_size_mb = _parse_positive_int(
        "MAX_FILE_SIZE_MB", os.getenv("MAX_FILE_SIZE_MB", ""), OFFICIAL_TELEGRAM_MAX_MB
    )
    max_concurrent_downloads = _parse_positive_int(
        "MAX_CONCURRENT_DOWNLOADS", os.getenv("MAX_CONCURRENT_DOWNLOADS", ""), 2
    )
    max_folder_files = _parse_positive_int(
        "MAX_FOLDER_FILES", os.getenv("MAX_FOLDER_FILES", ""), 500
    )
    max_folder_depth = _parse_non_negative_int(
        "MAX_FOLDER_DEPTH", os.getenv("MAX_FOLDER_DEPTH", ""), 3
    )
    folder_page_size = _parse_positive_int(
        "FOLDER_PAGE_SIZE", os.getenv("FOLDER_PAGE_SIZE", ""), 500
    )
    download_timeout_seconds = _parse_positive_int(
        "DOWNLOAD_TIMEOUT_SECONDS", os.getenv("DOWNLOAD_TIMEOUT_SECONDS", ""), 300
    )
    max_retries = _parse_positive_int("MAX_RETRIES", os.getenv("MAX_RETRIES", ""), 3)

    download_dir_raw = os.getenv("DOWNLOAD_DIR", "downloads").strip() or "downloads"
    download_dir = Path(download_dir_raw)

    telegram_api_base_url = os.getenv("TELEGRAM_API_BASE_URL", "").strip() or None
    if telegram_api_base_url:
        telegram_api_base_url = telegram_api_base_url.rstrip("/")

    log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"

    return Settings(
        bot_token=bot_token,
        channel_id=channel_id,
        authorized_user_ids=authorized_user_ids,
        send_to_chat=send_to_chat,
        max_file_size_mb=max_file_size_mb,
        max_concurrent_downloads=max_concurrent_downloads,
        max_folder_files=max_folder_files,
        max_folder_depth=max_folder_depth,
        folder_page_size=folder_page_size,
        download_dir=download_dir,
        telegram_api_base_url=telegram_api_base_url,
        download_timeout_seconds=download_timeout_seconds,
        max_retries=max_retries,
        log_level=log_level,
    )
