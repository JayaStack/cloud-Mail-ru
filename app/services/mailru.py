"""Cloud Mail.ru public share-link resolution service."""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import socket
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, unquote

import aiohttp

from app.utils.validators import (
    ValidationError,
    sanitize_filename,
    validate_download_url,
    validate_share_url,
)

logger = logging.getLogger(__name__)

DISPATCHER_URL = "https://cloud.mail.ru/api/v2/dispatcher?api=2"
FOLDER_API_URL = "https://cloud.mail.ru/api/v2/folder"
FOLDER_PAGE_SIZE = 500
MAX_FOLDER_DEPTH = 3
DEFAULT_MAX_FOLDER_FILES = 500


class MailRuError(Exception):
    """Base exception for Cloud Mail.ru integration errors."""


class LinkNotFoundError(MailRuError):
    """Raised when a Cloud Mail.ru public link does not exist or has expired."""


class LinkAccessDeniedError(MailRuError):
    """Raised when a Cloud Mail.ru link is private or password-protected."""


class MailRuServiceError(MailRuError):
    """Raised when Cloud Mail.ru returns an unexpected API or network error."""


@dataclass(frozen=True, slots=True)
class MailRuFileMetadata:
    """Resolved metadata and download URL for a single Cloud Mail.ru file."""

    name: str
    size: int
    mime_type: str
    weblink: str
    download_url: str
    public_url: str


@dataclass(frozen=True, slots=True)
class ResolvedShare:
    """Result of resolving a Cloud Mail.ru public file or folder link."""

    is_folder: bool
    root_name: str
    files: list[MailRuFileMetadata]


def create_mailru_connector() -> aiohttp.TCPConnector:
    """Create an IPv4-only TCPConnector to avoid IPv6 connection resets on cloud.mail.ru."""
    return aiohttp.TCPConnector(family=socket.AF_INET)


class MailRuClient:
    """Async client for resolving Cloud Mail.ru public share links."""

    def __init__(
        self,
        session: aiohttp.ClientSession | None = None,
        timeout_seconds: int = 30,
        max_retries: int = 3,
        max_folder_files: int = DEFAULT_MAX_FOLDER_FILES,
        max_folder_depth: int = MAX_FOLDER_DEPTH,
        folder_page_size: int = FOLDER_PAGE_SIZE,
    ) -> None:
        self._external_session = session
        self._own_session: aiohttp.ClientSession | None = None
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._max_retries = max(1, max_retries)
        self._max_folder_files = max(1, max_folder_files)
        self._max_folder_depth = max(0, max_folder_depth)
        self._folder_page_size = max(1, folder_page_size)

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

    async def _request_json(self, url: str) -> tuple[int, dict[str, Any]]:
        """Perform a GET request with exponential backoff retries on transient errors."""
        session = await self._get_session()
        last_exc: Exception | None = None

        for attempt in range(self._max_retries):
            try:
                async with session.get(url, allow_redirects=True) as resp:
                    status = resp.status
                    try:
                        payload = await resp.json(content_type=None)
                    except Exception as exc:
                        if status >= 500 and attempt < self._max_retries - 1:
                            await asyncio.sleep(2**attempt)
                            continue
                        raise MailRuServiceError(
                            f"Invalid JSON response from Cloud Mail.ru (HTTP {status})."
                        ) from exc

                    if status >= 500 and attempt < self._max_retries - 1:
                        await asyncio.sleep(2**attempt)
                        continue
                    return status, payload
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                last_exc = exc
                if attempt < self._max_retries - 1:
                    await asyncio.sleep(2**attempt)
                    continue
                break

        raise MailRuServiceError(
            f"Failed to contact Cloud Mail.ru after {self._max_retries} attempts: {last_exc}"
        )

    async def _get_weblink_get_base(self) -> str:
        """Query the Cloud Mail.ru dispatcher for the active weblink_get base URL."""
        status, payload = await self._request_json(DISPATCHER_URL)
        if status != 200:
            raise MailRuServiceError(f"Dispatcher returned HTTP {status}.")

        weblink_get = payload.get("body", {}).get("weblink_get") or []
        if not weblink_get or not isinstance(weblink_get, list):
            raise MailRuServiceError("Dispatcher response missing 'weblink_get' servers.")

        base_url = weblink_get[0].get("url", "")
        return validate_download_url(base_url)

    async def _fetch_folder_node(self, weblink: str) -> dict[str, Any]:
        """Fetch metadata for a public file or folder weblink, paginating large folders."""
        encoded = quote(unquote(weblink), safe="/")
        offset = 0
        first_body: dict[str, Any] | None = None
        all_items: list[dict[str, Any]] = []

        while True:
            url = f"{FOLDER_API_URL}?weblink={encoded}&offset={offset}&limit={self._folder_page_size}"
            status, payload = await self._request_json(url)

            body = payload.get("body")
            if status == 404:
                raise LinkNotFoundError("Public link not found or has expired.")
            if status == 403:
                raise LinkAccessDeniedError(
                    "This link is private or password-protected and cannot be accessed."
                )
            if status != 200 or not isinstance(body, dict):
                error_info = ""
                if isinstance(body, dict) and "weblink" in body:
                    error_info = str(body["weblink"].get("error", ""))
                if error_info in {"not_exists", "expired"}:
                    raise LinkNotFoundError("Public link not found or has expired.")
                if error_info in {"password_required", "access_denied", "forbidden"}:
                    raise LinkAccessDeniedError(
                        "This link is private or password-protected and cannot be accessed."
                    )
                raise MailRuServiceError(
                    f"Cloud Mail.ru metadata API returned HTTP {status}."
                )

            if first_body is None:
                first_body = body

            page_items = body.get("list") or []
            all_items.extend(page_items)

            if (
                body.get("type") != "folder"
                or len(page_items) < self._folder_page_size
                or len(all_items) >= self._max_folder_files
            ):
                break
            offset += self._folder_page_size

        if first_body is not None and first_body.get("type") == "folder":
            first_body = {**first_body, "list": all_items}
        return first_body or {}

    def _build_file_metadata(
        self,
        item: dict[str, Any],
        weblink_get_base: str,
        fallback_weblink: str,
    ) -> MailRuFileMetadata:
        raw_name = str(item.get("name") or "file")
        name = sanitize_filename(raw_name)
        size = int(item.get("size") or 0)
        item_weblink = str(item.get("weblink") or fallback_weblink).lstrip("/")

        download_url = validate_download_url(
            f"{weblink_get_base.rstrip('/')}/{item_weblink}"
        )
        public_url = f"https://cloud.mail.ru/public/{item_weblink}"
        mime_type = mimetypes.guess_type(name)[0] or "application/octet-stream"

        return MailRuFileMetadata(
            name=name,
            size=size,
            mime_type=mime_type,
            weblink=item_weblink,
            download_url=download_url,
            public_url=public_url,
        )

    async def _collect_folder_files(
        self,
        weblink: str,
        weblink_get_base: str,
        depth: int,
        collected: list[MailRuFileMetadata],
        seen_weblinks: set[str],
    ) -> tuple[bool, str]:
        """Recursively collect files from a public Cloud Mail.ru node."""
        body = await self._fetch_folder_node(weblink)
        node_type = body.get("type", "")
        root_name = sanitize_filename(str(body.get("name") or "shared"))

        if node_type == "file":
            meta = self._build_file_metadata(body, weblink_get_base, weblink)
            if meta.weblink not in seen_weblinks:
                seen_weblinks.add(meta.weblink)
                collected.append(meta)
            return False, root_name

        items = body.get("list") or []
        # Some single-file responses wrap the file inside list with kind/type == "file"
        if node_type != "folder" and len(items) == 1 and items[0].get("type") == "file":
            meta = self._build_file_metadata(items[0], weblink_get_base, weblink)
            if meta.weblink not in seen_weblinks:
                seen_weblinks.add(meta.weblink)
                collected.append(meta)
            return False, sanitize_filename(str(items[0].get("name") or root_name))

        for item in items:
            if len(collected) >= self._max_folder_files:
                break
            item_type = item.get("type")
            item_weblink = str(item.get("weblink") or "").lstrip("/")
            if item_type == "file":
                meta = self._build_file_metadata(item, weblink_get_base, item_weblink)
                if meta.weblink not in seen_weblinks:
                    seen_weblinks.add(meta.weblink)
                    collected.append(meta)
            elif item_type == "folder" and item_weblink and depth < self._max_folder_depth:
                await self._collect_folder_files(
                    item_weblink, weblink_get_base, depth + 1, collected, seen_weblinks
                )

        return True, root_name

    async def resolve(self, url: str) -> ResolvedShare:
        """Resolve a public Cloud Mail.ru URL into file metadata and download URLs."""
        try:
            weblink = validate_share_url(url)
        except ValidationError as exc:
            raise MailRuError(str(exc)) from exc

        weblink_get_base = await self._get_weblink_get_base()
        files: list[MailRuFileMetadata] = []
        seen_weblinks: set[str] = set()
        is_folder, root_name = await self._collect_folder_files(
            weblink=weblink,
            weblink_get_base=weblink_get_base,
            depth=0,
            collected=files,
            seen_weblinks=seen_weblinks,
        )

        if not files:
            raise LinkNotFoundError("No downloadable files found at this public link.")

        return ResolvedShare(is_folder=is_folder, root_name=root_name, files=files)
