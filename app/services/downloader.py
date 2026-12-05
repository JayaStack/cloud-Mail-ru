"""Asynchronous streaming file downloader with SSRF protection, retries, and integrity checks."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin

import aiofiles
import aiohttp

from app.services.mailru import MailRuFileMetadata, create_mailru_connector
from app.utils.validators import sanitize_filename, validate_download_url

logger = logging.getLogger(__name__)

CHUNK_SIZE = 65536  # 64 KiB
MAX_REDIRECTS = 5

ProgressCallback = Callable[[int, int | None], Awaitable[None]]


class DownloadError(Exception):
    """Base exception for file download failures."""


class FileTooLargeError(DownloadError):
    """Raised when a file exceeds the configured maximum file size."""


class FileIntegrityError(DownloadError):
    """Raised when downloaded file size or content fails verification."""


@dataclass(frozen=True, slots=True)
class DownloadedFile:
    """Represents a verified downloaded file on disk."""

    path: Path
    original_name: str
    size: int
    mime_type: str
    sha256: str


class FileDownloader:
    """Streams files from validated Cloud Mail.ru URLs to temporary disk storage."""

    def __init__(
        self,
        download_dir: Path,
        max_file_size_bytes: int,
        max_concurrent_downloads: int = 2,
        timeout_seconds: int = 300,
        max_retries: int = 3,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self._download_dir = download_dir
        self._max_file_size_bytes = max_file_size_bytes
        self._semaphore = asyncio.Semaphore(max(1, max_concurrent_downloads))
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._max_retries = max(1, max_retries)
        self._external_session = session
        self._own_session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._external_session is not None:
            return self._external_session
        if self._own_session is None or self._own_session.closed:
            self._own_session = aiohttp.ClientSession(
                connector=create_mailru_connector(),
                timeout=self._timeout,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    )
                },
            )
        return self._own_session

    async def close(self) -> None:
        """Close the internally managed HTTP session if one was created."""
        if self._own_session is not None and not self._own_session.closed:
            await self._own_session.close()
            self._own_session = None

    def _build_temp_path(self, filename: str) -> Path:
        safe_name = sanitize_filename(filename)
        unique_prefix = uuid.uuid4().hex[:12]
        return self._download_dir / f"{unique_prefix}_{safe_name}"

    @staticmethod
    def cleanup_file(path: Path | None) -> None:
        """Safely delete a temporary file if it exists."""
        if path is None:
            return
        try:
            if path.exists():
                path.unlink()
        except OSError as exc:
            logger.warning("Failed to remove temporary file %s: %s", path.name, exc)

    async def _open_with_validated_redirects(
        self, session: aiohttp.ClientSession, start_url: str
    ) -> aiohttp.ClientResponse:
        """Follow HTTP redirects manually, validating every hop against SSRF rules."""
        current_url = validate_download_url(start_url)
        for _ in range(MAX_REDIRECTS):
            resp = await session.get(current_url, allow_redirects=False)
            if resp.status in {301, 302, 303, 307, 308}:
                location = resp.headers.get("Location")
                await resp.release()
                if not location:
                    raise DownloadError("Redirect response missing Location header.")
                next_url = urljoin(current_url, location)
                current_url = validate_download_url(next_url)
                continue
            return resp
        raise DownloadError("Too many redirects while downloading file.")

    async def download(
        self,
        metadata: MailRuFileMetadata,
        on_progress: ProgressCallback | None = None,
    ) -> DownloadedFile:
        """Download and verify a file described by MailRuFileMetadata."""
        if metadata.size > self._max_file_size_bytes:
            raise FileTooLargeError(
                f"{metadata.name} is {metadata.size / (1024 * 1024):.1f} MB, "
                f"which exceeds the {self._max_file_size_bytes / (1024 * 1024):.0f} MB limit."
            )

        self._download_dir.mkdir(parents=True, exist_ok=True)
        temp_path = self._build_temp_path(metadata.name)

        async with self._semaphore:
            last_exc: Exception | None = None
            for attempt in range(self._max_retries):
                try:
                    return await self._download_once(metadata, temp_path, on_progress)
                except (FileTooLargeError, FileIntegrityError, asyncio.CancelledError):
                    self.cleanup_file(temp_path)
                    raise
                except (aiohttp.ClientError, asyncio.TimeoutError, DownloadError) as exc:
                    self.cleanup_file(temp_path)
                    last_exc = exc
                    if attempt < self._max_retries - 1:
                        delay = 2**attempt
                        logger.warning(
                            "Download attempt %d/%d failed for %s (%s); retrying in %ds",
                            attempt + 1,
                            self._max_retries,
                            metadata.name,
                            type(exc).__name__,
                            delay,
                        )
                        await asyncio.sleep(delay)
                        continue
                    break
                except Exception:
                    self.cleanup_file(temp_path)
                    raise

            raise DownloadError(
                f"Failed to download {metadata.name} after {self._max_retries} attempts: {last_exc}"
            )

    async def _download_once(
        self,
        metadata: MailRuFileMetadata,
        temp_path: Path,
        on_progress: ProgressCallback | None,
    ) -> DownloadedFile:
        session = await self._get_session()
        resp = await self._open_with_validated_redirects(session, metadata.download_url)
        try:
            if resp.status >= 500:
                raise DownloadError(f"Upstream server returned HTTP {resp.status}.")
            if resp.status != 200:
                raise DownloadError(
                    f"Download failed with HTTP {resp.status} for {metadata.name}."
                )

            content_length_hdr = resp.headers.get("Content-Length")
            content_length = int(content_length_hdr) if content_length_hdr and content_length_hdr.isdigit() else None
            total_bytes = content_length or (metadata.size if metadata.size > 0 else None)

            if content_length is not None and content_length > self._max_file_size_bytes:
                raise FileTooLargeError(
                    f"{metadata.name} is {content_length / (1024 * 1024):.1f} MB, "
                    f"which exceeds the {self._max_file_size_bytes / (1024 * 1024):.0f} MB limit."
                )

            content_type = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if content_type == "text/html" and not metadata.name.lower().endswith((".html", ".htm")):
                raise FileIntegrityError(
                    "Received an HTML page instead of the expected file content."
                )

            downloaded = 0
            hasher = hashlib.sha256()

            async with aiofiles.open(temp_path, "wb") as fp:
                async for chunk in resp.content.iter_chunked(CHUNK_SIZE):
                    if not chunk:
                        continue
                    downloaded += len(chunk)
                    if downloaded > self._max_file_size_bytes:
                        raise FileTooLargeError(
                            f"{metadata.name} exceeded the "
                            f"{self._max_file_size_bytes / (1024 * 1024):.0f} MB size limit."
                        )
                    hasher.update(chunk)
                    await fp.write(chunk)
                    if on_progress is not None:
                        await on_progress(downloaded, total_bytes)

            self._verify_downloaded_file(temp_path, downloaded, content_length, metadata.size)

            resolved_mime = content_type or metadata.mime_type
            return DownloadedFile(
                path=temp_path,
                original_name=metadata.name,
                size=downloaded,
                mime_type=resolved_mime,
                sha256=hasher.hexdigest(),
            )
        finally:
            await resp.release()

    @staticmethod
    def _verify_downloaded_file(
        path: Path,
        downloaded: int,
        content_length: int | None,
        expected_size: int,
    ) -> None:
        if not path.exists():
            raise FileIntegrityError("Downloaded file is missing from temporary storage.")
        actual_size = path.stat().st_size
        if actual_size == 0:
            raise FileIntegrityError("Downloaded file is empty (0 bytes).")
        if actual_size != downloaded:
            raise FileIntegrityError(
                f"Disk size mismatch: expected {downloaded} bytes, found {actual_size} bytes."
            )
        if content_length is not None and actual_size != content_length:
            raise FileIntegrityError(
                f"Incomplete download: expected {content_length} bytes, received {actual_size} bytes."
            )
        if expected_size > 0 and actual_size != expected_size:
            raise FileIntegrityError(
                f"File size mismatch: metadata reported {expected_size} bytes, "
                f"received {actual_size} bytes."
            )
