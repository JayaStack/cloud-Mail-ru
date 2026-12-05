"""Tests for URL, SSRF, and filename validation helpers."""

from __future__ import annotations

import pytest

from app.utils.validators import (
    ValidationError,
    extract_cloud_mailru_urls,
    sanitize_filename,
    validate_download_url,
    validate_share_url,
)


def test_validate_share_url_valid() -> None:
    assert validate_share_url("https://cloud.mail.ru/public/ABCD/123456789") == "ABCD/123456789"
    assert (
        validate_share_url("https://cloud.mail.ru/public/ABCD/123456789/sub/file.pdf?x=1")
        == "ABCD/123456789/sub/file.pdf"
    )


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "ftp://cloud.mail.ru/public/ABCD/1234",
        "https://evil.com/public/ABCD/1234",
        "https://127.0.0.1/public/ABCD/1234",
        "https://192.168.1.10/public/ABCD/1234",
        "https://localhost/public/ABCD/1234",
        "https://user:pass@cloud.mail.ru/public/ABCD/1234",
        "https://cloud.mail.ru/private/ABCD/1234",
        "https://cloud.mail.ru/public/onlyone",
        "https://cloud.mail.ru/public/ABCD/../secret",
    ],
)
def test_validate_share_url_rejects_invalid_and_ssrf(bad_url: str) -> None:
    with pytest.raises(ValidationError):
        validate_share_url(bad_url)


def test_validate_download_url() -> None:
    valid = "https://cloclo66.cloud.mail.ru/public/token/g/no/ABCD/1234"
    assert validate_download_url(valid) == valid

    with pytest.raises(ValidationError):
        validate_download_url("http://cloclo66.cloud.mail.ru/public/token")
    with pytest.raises(ValidationError):
        validate_download_url("https://10.0.0.1/file.zip")
    with pytest.raises(ValidationError):
        validate_download_url("https://attacker.example.com/file.zip")


def test_extract_cloud_mailru_urls() -> None:
    text = (
        "Here are two files:\n"
        "https://cloud.mail.ru/public/AAA/111, and "
        "https://cloud.mail.ru/public/BBB/222%20test.\n"
        "Duplicate: https://cloud.mail.ru/public/AAA/111/\n"
        "Duplicate query: https://cloud.mail.ru/public/AAA/111?x=1\n"
        "Other: https://google.com/foo"
    )
    assert extract_cloud_mailru_urls(text) == [
        "https://cloud.mail.ru/public/AAA/111",
        "https://cloud.mail.ru/public/BBB/222%20test",
    ]


def test_sanitize_filename() -> None:
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("report:final?.pdf") == "report_final_.pdf"
    assert sanitize_filename("...") == "..."
    assert sanitize_filename("..") == "downloaded_file"
