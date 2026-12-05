"""Tests for centralized configuration loading."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings, load_settings


@pytest.fixture(autouse=True)
def _disable_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent a local .env file from affecting unit tests."""
    monkeypatch.setattr("app.config.load_dotenv", lambda *args, **kwargs: False)


def test_load_settings_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123456:ABC-DEF")
    monkeypatch.setenv("CHANNEL_ID", "-1001234567890")
    monkeypatch.setenv("AUTHORIZED_USER_IDS", "111, 222,333")
    monkeypatch.setenv("MAX_FILE_SIZE_MB", "45")
    monkeypatch.setenv("MAX_CONCURRENT_DOWNLOADS", "3")
    monkeypatch.setenv("DOWNLOAD_DIR", "tmp_dl")
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "")

    settings = load_settings()

    assert isinstance(settings, Settings)
    assert settings.bot_token == "123456:ABC-DEF"
    assert settings.channel_id == -1001234567890
    assert settings.authorized_user_ids == frozenset({111, 222, 333})
    assert settings.max_file_size_mb == 45
    assert settings.max_file_size_bytes == 45 * 1024 * 1024
    assert settings.max_concurrent_downloads == 3
    assert settings.download_dir == Path("tmp_dl")
    assert settings.uses_local_bot_api is False
    assert settings.effective_telegram_limit_bytes == 45 * 1024 * 1024


def test_load_settings_channel_username(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:XYZ")
    monkeypatch.setenv("CHANNEL_ID", "@my_channel")
    monkeypatch.setenv("AUTHORIZED_USER_IDS", "")

    settings = load_settings()
    assert settings.channel_id == "@my_channel"
    assert settings.authorized_user_ids == frozenset()


def test_load_settings_missing_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.setenv("CHANNEL_ID", "@my_channel")

    with pytest.raises(ValueError, match="BOT_TOKEN"):
        load_settings()


def test_load_settings_invalid_user_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:XYZ")
    monkeypatch.setenv("CHANNEL_ID", "@my_channel")
    monkeypatch.setenv("AUTHORIZED_USER_IDS", "123,not_an_int")

    with pytest.raises(ValueError, match="AUTHORIZED_USER_IDS"):
        load_settings()


def test_load_settings_local_bot_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:XYZ")
    monkeypatch.setenv("CHANNEL_ID", "-100999")
    monkeypatch.setenv("MAX_FILE_SIZE_MB", "1500")
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "http://telegram-bot-api:8081/")

    settings = load_settings()
    assert settings.uses_local_bot_api is True
    assert settings.telegram_api_base_url == "http://telegram-bot-api:8081"
    assert settings.effective_telegram_limit_bytes == 1500 * 1024 * 1024


def test_load_settings_bot_chat_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:XYZ")
    monkeypatch.delenv("CHANNEL_ID", raising=False)
    monkeypatch.setenv("SEND_TO_CHAT", "true")

    settings = load_settings()
    assert settings.channel_id is None
    assert settings.send_to_chat is True


def test_load_settings_requires_channel_or_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:XYZ")
    monkeypatch.delenv("CHANNEL_ID", raising=False)
    monkeypatch.setenv("SEND_TO_CHAT", "false")

    with pytest.raises(ValueError, match="CHANNEL_ID or SEND_TO_CHAT"):
        load_settings()


def test_load_settings_folder_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:XYZ")
    monkeypatch.setenv("MAX_FOLDER_FILES", "1000")
    monkeypatch.setenv("MAX_FOLDER_DEPTH", "5")
    monkeypatch.setenv("FOLDER_PAGE_SIZE", "250")

    settings = load_settings()
    assert settings.max_folder_files == 1000
    assert settings.max_folder_depth == 5
    assert settings.folder_page_size == 250
