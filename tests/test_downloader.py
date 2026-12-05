"""Tests for asynchronous file downloader, integrity checks, and concurrency limits."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import pytest

from app.services.downloader import (
    DownloadError,
    FileDownloader,
    FileIntegrityError,
    FileTooLargeError,
)
from app.services.mailru import MailRuFileMetadata


class _FakeContent:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def iter_chunked(self, _size: int):
        for chunk in self._chunks:
            await asyncio.sleep(0)
            yield chunk


class _FakeResponse:
    def __init__(
        self,
        status: int = 200,
        chunks: list[bytes] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = status
        self.headers = headers or {}
        self.content = _FakeContent(chunks or [])

    async def release(self) -> None:
        return None


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.closed = False

    async def get(self, _url: str, allow_redirects: bool = False) -> _FakeResponse:
        assert allow_redirects is False
        return self._responses.pop(0)

    async def close(self) -> None:
        self.closed = True


def _make_meta(name: str = "test.bin", size: int = 10) -> MailRuFileMetadata:
    return MailRuFileMetadata(
        name=name,
        size=size,
        mime_type="application/octet-stream",
        weblink="ABCD/1234",
        download_url="https://cloclo66.cloud.mail.ru/public/tok/g/no/ABCD/1234",
        public_url="https://cloud.mail.ru/public/ABCD/1234",
    )


async def test_download_success_and_integrity(tmp_path: Path) -> None:
    payload = b"hello cloud mailru!"
    session = _FakeSession(
        [
            _FakeResponse(
                status=200,
                chunks=[payload[:6], payload[6:]],
                headers={
                    "Content-Length": str(len(payload)),
                    "Content-Type": "application/octet-stream",
                },
            )
        ]
    )
    downloader = FileDownloader(
        download_dir=tmp_path,
        max_file_size_bytes=1024 * 1024,
        session=session,  # type: ignore[arg-type]
    )

    progress_events: list[tuple[int, int | None]] = []

    async def on_progress(done: int, total: int | None) -> None:
        progress_events.append((done, total))

    result = await downloader.download(_make_meta("sample.txt", len(payload)), on_progress)
    try:
        assert result.path.exists()
        assert result.path.read_bytes() == payload
        assert result.size == len(payload)
        assert result.sha256 == hashlib.sha256(payload).hexdigest()
        assert progress_events[-1] == (len(payload), len(payload))
    finally:
        downloader.cleanup_file(result.path)
        assert not result.path.exists()


async def test_download_rejects_large_file_from_metadata(tmp_path: Path) -> None:
    downloader = FileDownloader(
        download_dir=tmp_path,
        max_file_size_bytes=100,
    )
    with pytest.raises(FileTooLargeError):
        await downloader.download(_make_meta("big.zip", 500))


async def test_download_rejects_html_error_page(tmp_path: Path) -> None:
    html = b"<html><body>Error</body></html>"
    session = _FakeSession(
        [
            _FakeResponse(
                status=200,
                chunks=[html],
                headers={"Content-Length": str(len(html)), "Content-Type": "text/html; charset=utf-8"},
            )
        ]
    )
    downloader = FileDownloader(
        download_dir=tmp_path,
        max_file_size_bytes=1024 * 1024,
        session=session,  # type: ignore[arg-type]
    )
    with pytest.raises(FileIntegrityError, match="HTML"):
        await downloader.download(_make_meta("video.mp4", len(html)))
    assert list(tmp_path.iterdir()) == []


async def test_download_retries_on_500_then_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fast_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)

    payload = b"ok-data"
    session = _FakeSession(
        [
            _FakeResponse(status=503),
            _FakeResponse(
                status=200,
                chunks=[payload],
                headers={"Content-Length": str(len(payload))},
            ),
        ]
    )
    downloader = FileDownloader(
        download_dir=tmp_path,
        max_file_size_bytes=1024,
        max_retries=2,
        session=session,  # type: ignore[arg-type]
    )
    result = await downloader.download(_make_meta("retry.bin", len(payload)))
    try:
        assert result.size == len(payload)
    finally:
        downloader.cleanup_file(result.path)


async def test_download_respects_concurrency_limit(tmp_path: Path) -> None:
    active = 0
    max_seen = 0

    class _SlowDownloader(FileDownloader):
        async def _download_once(self, metadata: Any, temp_path: Path, on_progress: Any) -> Any:
            nonlocal active, max_seen
            active += 1
            max_seen = max(max_seen, active)
            await asyncio.sleep(0.03)
            active -= 1
            temp_path.write_bytes(b"123")
            return temp_path

    downloader = _SlowDownloader(
        download_dir=tmp_path,
        max_file_size_bytes=1024,
        max_concurrent_downloads=2,
    )
    tasks = [downloader.download(_make_meta(f"f{i}.bin", 3)) for i in range(4)]
    paths = await asyncio.gather(*tasks)
    for p in paths:
        downloader.cleanup_file(p)
    assert max_seen <= 2
