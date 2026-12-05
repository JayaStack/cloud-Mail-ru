# Cloud Mail.ru → Telegram Auto-Forwarder

A production-ready asynchronous Telegram bot built with Python 3.12+, `aiogram` 3.x, and `aiohttp` that resolves public **Cloud Mail.ru** share links, downloads files with integrity checks, and forwards them to a configured Telegram channel.

---

## Features

- **Authorized Access Only**: Restricts all commands and link processing to `AUTHORIZED_USER_IDS` (fail-closed by default).
- **Bot Commands**:
  - `/start` — Welcome message and active file size limit
  - `/help` — Usage instructions and configuration summary
  - `/status` — Uptime, target channel, active downloads, and transfer counters
- **Cloud Mail.ru Public Share Resolution**:
  - Supports public shared **files** and public shared **folders** (up to 50 files, depth 3) via Cloud Mail.ru's public `/api/v2/dispatcher` and `/api/v2/folder` endpoints.
  - Clearly rejects expired/missing links (`404` / `not_exists`) and private/password-protected links (`403` / `password_required`) without attempting any bypass.
- **Reliable Streaming Downloads & Integrity Checks**:
  - Streams chunks to temporary storage with `aiohttp` + `aiofiles`.
  - Validates URLs and every HTTP redirect hop against SSRF (blocks non-HTTPS download URLs, private/loopback IPs, and non-Cloud Mail.ru hosts).
  - Verifies `Content-Length`, metadata size, non-empty output, SHA-256 checksum, and rejects unexpected HTML error pages.
  - Limits concurrent downloads via `asyncio.Semaphore` and prevents duplicate in-flight URL processing.
  - Always deletes temporary files after upload or failure.
- **Telegram Channel Upload**:
  - Verifies the bot is an administrator with `Post Messages` permission in `CHANNEL_ID`.
  - Preserves original filenames.
  - Supports both the **Official Telegram Bot API** (50 MB limit) and a **self-hosted Telegram Bot API server** (up to 2000 MB).

---

## API Limitations & Design Notes

1. **Cloud Mail.ru Public API**: Cloud Mail.ru does not publish an official public-link SDK. This project isolates all Cloud Mail.ru HTTP interactions inside `app/services/mailru.py` (`MailRuClient`) using `/api/v2/dispatcher?api=2` and `/api/v2/folder`.
2. **IPv4 Connector**: On some dual-stack networks, `cloud.mail.ru` resets IPv6 TLS connections. `create_mailru_connector()` configures `aiohttp.TCPConnector(family=socket.AF_INET)` for reliable IPv4 connections.
3. **Private / Password-Protected Links**: Only public, unauthenticated share links (`https://cloud.mail.ru/public/...`) are supported. Password-protected or private links are rejected.
4. **Telegram File Size Limit**:
   - **Official Bot API**: Bots can upload files up to **50 MB**.
   - **Self-Hosted Bot API**: By running `aiogram/telegram-bot-api` (included in `docker-compose.yml` under the `local-api` profile) and setting `TELEGRAM_API_BASE_URL`, bots can upload files up to **2000 MB**. Files exceeding the active limit are rejected before downloading; files are never silently truncated.

---

## Project Structure

```text
cloud-telegram-bot/
├── app/
│   ├── __init__.py
│   ├── bot.py
│   ├── config.py
│   ├── handlers/
│   │   ├── links.py
│   │   ├── start.py
│   │   └── status.py
│   ├── services/
│   │   ├── downloader.py
│   │   ├── mailru.py
│   │   └── telegram_uploader.py
│   └── utils/
│       ├── progress.py
│       └── validators.py
├── downloads/
├── tests/
├── .env.example
├── .gitignore
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── requirements.txt
└── README.md
```

---

## Configuration

Copy `.env.example` to `.env` and fill in your values:

```bash
cp .env.example .env
```

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `BOT_TOKEN` | Yes | — | Telegram bot token from [@BotFather](https://t.me/BotFather) |
| `CHANNEL_ID` | No* | — | Target channel ID (e.g. `-1001234567890`) or `@channel_username` |
| `SEND_TO_CHAT` | No | `true` | Send downloaded files directly in the bot chat (`true`/`false`). *At least one of `CHANNEL_ID` or `SEND_TO_CHAT=true` must be set. |
| `AUTHORIZED_USER_IDS` | Yes | — | Comma-separated Telegram user IDs allowed to use the bot |
| `MAX_FILE_SIZE_MB` | No | `50` | Maximum file size in MB (capped at 50 MB for official Bot API, 2000 MB for self-hosted) |
| `MAX_CONCURRENT_DOWNLOADS` | No | `2` | Maximum simultaneous file downloads |
| `MAX_FOLDER_FILES` | No | `500` | Maximum number of files collected from a single shared folder |
| `MAX_FOLDER_DEPTH` | No | `3` | Maximum nested subfolder depth to scan inside a shared folder |
| `FOLDER_PAGE_SIZE` | No | `500` | Page size (`limit`) used when paginating Cloud Mail.ru folder listings |
| `DOWNLOAD_DIR` | No | `downloads` | Directory for temporary downloaded files |
| `TELEGRAM_API_BASE_URL` | No | *(empty)* | Optional self-hosted Bot API URL (e.g. `http://telegram-bot-api:8081`) |
| `DOWNLOAD_TIMEOUT_SECONDS` | No | `300` | Total HTTP timeout per download |
| `MAX_RETRIES` | No | `3` | Retry attempts with exponential backoff |
| `LOG_LEVEL` | No | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |

> **Important**: Add your bot as an **Administrator** to the target Telegram channel with the **Post Messages** permission enabled.

---

## Local Installation & Running

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Configure environment
cp .env.example .env
# Edit .env with BOT_TOKEN, CHANNEL_ID, AUTHORIZED_USER_IDS

# Run the bot
python -m app.bot
```

### Running Tests

```bash
pip install pytest pytest-asyncio
pytest -v
```

---

## Docker Deployment

### Standard Deployment (Official Bot API, up to 50 MB)

```bash
cp .env.example .env
# Edit .env
docker compose up -d --build
```

### Large-File Deployment (Self-Hosted Bot API, up to 2000 MB)

1. Obtain `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` from [my.telegram.org](https://my.telegram.org).
2. Add them to `.env` along with:
   ```env
   TELEGRAM_API_BASE_URL=http://telegram-bot-api:8081
   MAX_FILE_SIZE_MB=2000
   ```
3. Start both services using the `local-api` profile:
   ```bash
   docker compose --profile local-api up -d --build
   ```

View logs:
```bash
docker compose logs -f bot
```
