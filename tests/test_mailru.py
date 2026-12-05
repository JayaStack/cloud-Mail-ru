"""Tests for Cloud Mail.ru public link resolution service."""

from __future__ import annotations

from typing import Any

import pytest

from app.services.mailru import (
    LinkAccessDeniedError,
    LinkNotFoundError,
    MailRuClient,
    MailRuError,
)


class _FakeMailRuClient(MailRuClient):
    """Test double that stubs _request_json responses by URL substring."""

    def __init__(self, responses: dict[str, tuple[int, dict[str, Any]]]) -> None:
        super().__init__()
        self._responses = responses

    async def _request_json(self, url: str) -> tuple[int, dict[str, Any]]:
        for key, value in self._responses.items():
            if key in url:
                return value
        raise AssertionError(f"Unexpected URL requested: {url}")


async def test_resolve_single_file() -> None:
    client = _FakeMailRuClient(
        {
            "dispatcher": (
                200,
                {
                    "body": {
                        "weblink_get": [
                            {"url": "https://cloclo66.cloud.mail.ru/public/tok/g/no"}
                        ]
                    }
                },
            ),
            "folder?weblink=ABCD/1234": (
                200,
                {
                    "body": {
                        "type": "file",
                        "name": "archive.zip",
                        "size": 10240,
                        "weblink": "ABCD/1234",
                    }
                },
            ),
        }
    )

    resolved = await client.resolve("https://cloud.mail.ru/public/ABCD/1234")
    assert resolved.is_folder is False
    assert resolved.root_name == "archive.zip"
    assert len(resolved.files) == 1
    f = resolved.files[0]
    assert f.name == "archive.zip"
    assert f.size == 10240
    assert f.mime_type == "application/zip"
    assert f.download_url == "https://cloclo66.cloud.mail.ru/public/tok/g/no/ABCD/1234"


async def test_resolve_public_folder_with_multiple_files() -> None:
    client = _FakeMailRuClient(
        {
            "dispatcher": (
                200,
                {
                    "body": {
                        "weblink_get": [
                            {"url": "https://cloclo66.cloud.mail.ru/public/tok/g/no"}
                        ]
                    }
                },
            ),
            "folder?weblink=FOLD/999": (
                200,
                {
                    "body": {
                        "type": "folder",
                        "name": "Photos",
                        "list": [
                            {
                                "type": "file",
                                "name": "img1.jpg",
                                "size": 2048,
                                "weblink": "FOLD/999/img1.jpg",
                            },
                            {
                                "type": "file",
                                "name": "notes.txt",
                                "size": 512,
                                "weblink": "FOLD/999/notes.txt",
                            },
                        ],
                    }
                },
            ),
        }
    )

    resolved = await client.resolve("https://cloud.mail.ru/public/FOLD/999")
    assert resolved.is_folder is True
    assert resolved.root_name == "Photos"
    assert [f.name for f in resolved.files] == ["img1.jpg", "notes.txt"]
    assert resolved.files[0].mime_type == "image/jpeg"


async def test_resolve_expired_or_missing_link() -> None:
    client = _FakeMailRuClient(
        {
            "dispatcher": (
                200,
                {
                    "body": {
                        "weblink_get": [
                            {"url": "https://cloclo66.cloud.mail.ru/public/tok/g/no"}
                        ]
                    }
                },
            ),
            "folder?weblink=BAD/LINK": (
                404,
                {"body": {"weblink": {"value": "BAD/LINK", "error": "not_exists"}}},
            ),
        }
    )

    with pytest.raises(LinkNotFoundError):
        await client.resolve("https://cloud.mail.ru/public/BAD/LINK")


async def test_resolve_password_protected_link() -> None:
    client = _FakeMailRuClient(
        {
            "dispatcher": (
                200,
                {
                    "body": {
                        "weblink_get": [
                            {"url": "https://cloclo66.cloud.mail.ru/public/tok/g/no"}
                        ]
                    }
                },
            ),
            "folder?weblink=PRIV/LINK": (
                403,
                {"body": {"weblink": {"value": "PRIV/LINK", "error": "password_required"}}},
            ),
        }
    )

    with pytest.raises(LinkAccessDeniedError):
        await client.resolve("https://cloud.mail.ru/public/PRIV/LINK")


async def test_resolve_rejects_invalid_domain() -> None:
    client = _FakeMailRuClient({})
    with pytest.raises(MailRuError, match="Unsupported domain"):
        await client.resolve("https://dropbox.com/s/abc/file.zip")


async def test_resolve_deduplicates_folder_weblinks() -> None:
    client = _FakeMailRuClient(
        {
            "dispatcher": (
                200,
                {
                    "body": {
                        "weblink_get": [
                            {"url": "https://cloclo66.cloud.mail.ru/public/tok/g/no"}
                        ]
                    }
                },
            ),
            "folder?weblink=FOLD/DUP": (
                200,
                {
                    "body": {
                        "type": "folder",
                        "name": "Videos",
                        "list": [
                            {
                                "type": "file",
                                "name": "video1.mp4",
                                "size": 2048,
                                "weblink": "FOLD/DUP/video1.mp4",
                            },
                            {
                                "type": "file",
                                "name": "video1.mp4",
                                "size": 2048,
                                "weblink": "FOLD/DUP/video1.mp4",
                            },
                        ],
                    }
                },
            ),
        }
    )

    resolved = await client.resolve("https://cloud.mail.ru/public/FOLD/DUP")
    assert len(resolved.files) == 1
    assert resolved.files[0].name == "video1.mp4"


async def test_resolve_paginates_large_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.mailru as mailru_mod

    monkeypatch.setattr(mailru_mod, "FOLDER_PAGE_SIZE", 2)

    page1_items = [
        {"type": "file", "name": f"f{i}.mp4", "size": 100, "weblink": f"FOLD/BIG/f{i}.mp4"}
        for i in range(2)
    ]
    page2_items = [
        {"type": "file", "name": "f2.mp4", "size": 100, "weblink": "FOLD/BIG/f2.mp4"}
    ]

    client = _FakeMailRuClient(
        {
            "dispatcher": (
                200,
                {"body": {"weblink_get": [{"url": "https://cloclo66.cloud.mail.ru/public/tok/g/no"}]}},
            ),
            "offset=0&limit=2": (
                200,
                {"body": {"type": "folder", "name": "BigFolder", "list": page1_items}},
            ),
            "offset=2&limit=2": (
                200,
                {"body": {"type": "folder", "name": "BigFolder", "list": page2_items}},
            ),
        }
    )

    resolved = await client.resolve("https://cloud.mail.ru/public/FOLD/BIG")
    assert [f.name for f in resolved.files] == ["f0.mp4", "f1.mp4", "f2.mp4"]
