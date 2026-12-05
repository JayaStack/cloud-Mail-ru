"""URL, SSRF, and filename validation helpers."""

from __future__ import annotations

import ipaddress
import re
from pathlib import PurePosixPath
from urllib.parse import urlparse

ALLOWED_SHARE_HOSTS: frozenset[str] = frozenset({"cloud.mail.ru"})
ALLOWED_DOWNLOAD_HOST_SUFFIXES: tuple[str, ...] = (".cloud.mail.ru", ".datacloudmail.ru")

# Matches public Cloud Mail.ru URLs in free-form message text
CLOUD_MAILRU_URL_REGEX = re.compile(
    r"https?://cloud\.mail\.ru/public/\S+",
    re.IGNORECASE,
)


class ValidationError(ValueError):
    """Raised when a URL or filename fails security or format validation."""


def is_ip_address_blocked(host: str) -> bool:
    """Return True if host is an IP literal in a private, loopback, or reserved range."""
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_share_url(url: str) -> str:
    """Validate a Cloud Mail.ru public share URL and return its normalized weblink ID.

    Rejects non-HTTP(S) schemes, non-Cloud Mail.ru domains, credentials in URLs,
    and private/loopback IP hosts (SSRF protection).
    """
    raw = url.strip()
    if not raw:
        raise ValidationError("URL must not be empty.")

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValidationError(f"Unsupported URL scheme: {parsed.scheme or 'none'}.")

    if parsed.username or parsed.password:
        raise ValidationError("URLs containing embedded credentials are not allowed.")

    host = (parsed.hostname or "").lower()
    if not host:
        raise ValidationError("URL is missing a hostname.")

    if is_ip_address_blocked(host) or host == "localhost":
        raise ValidationError("Access to local or private network addresses is forbidden.")

    if host not in ALLOWED_SHARE_HOSTS:
        raise ValidationError(
            f"Unsupported domain {host!r}. Only cloud.mail.ru public links are supported."
        )

    # Expected path: /public/<part1>/<part2>[/...]
    path = parsed.path.rstrip("/")
    if not path.startswith("/public/"):
        raise ValidationError("URL must be a public Cloud Mail.ru share link (/public/...).")

    weblink = path[len("/public/") :]
    segments = [seg for seg in weblink.split("/") if seg]
    if len(segments) < 2:
        raise ValidationError("Incomplete Cloud Mail.ru public link.")

    if any(seg in {".", ".."} for seg in segments):
        raise ValidationError("Invalid path traversal segment in URL.")

    return "/".join(segments)


def validate_download_url(url: str) -> str:
    """Validate a resolved Cloud Mail.ru download URL against SSRF and host allowlists."""
    raw = url.strip()
    parsed = urlparse(raw)

    if parsed.scheme.lower() != "https":
        raise ValidationError(f"Download URL must use HTTPS, got {parsed.scheme!r}.")

    if parsed.username or parsed.password:
        raise ValidationError("Download URL must not contain credentials.")

    host = (parsed.hostname or "").lower()
    if not host or host == "localhost" or is_ip_address_blocked(host):
        raise ValidationError("Download URL points to a disallowed host or IP.")

    if host not in ALLOWED_SHARE_HOSTS and not any(
        host.endswith(suffix) for suffix in ALLOWED_DOWNLOAD_HOST_SUFFIXES
    ):
        raise ValidationError(f"Download host {host!r} is not in the Cloud Mail.ru allowlist.")

    return raw


def extract_cloud_mailru_urls(text: str) -> list[str]:
    """Extract unique Cloud Mail.ru public URLs from message text preserving order."""
    seen_keys: set[str] = set()
    urls: list[str] = []
    for match in CLOUD_MAILRU_URL_REGEX.finditer(text):
        candidate = match.group(0).rstrip(".,;:!?)\"'")
        try:
            dedup_key = validate_share_url(candidate)
        except ValidationError:
            dedup_key = candidate.rstrip("/")
        if dedup_key not in seen_keys:
            seen_keys.add(dedup_key)
            urls.append(candidate)
    return urls


def sanitize_filename(name: str, fallback: str = "downloaded_file") -> str:
    """Sanitize a filename so it cannot escape the download directory."""
    # Strip directory components and null bytes
    cleaned = PurePosixPath(name.replace("\\", "/").replace("\x00", "")).name.strip()
    # Replace control characters or path-like characters
    cleaned = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "_", cleaned)
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned
