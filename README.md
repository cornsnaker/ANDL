# ANDL — Anime Downloader & Telegram Controller

<p align="center">
  <strong>Crunchyroll · HIDIVE · Telegram · aniDL</strong><br>
  A self-hosted Telegram interface for anime downloads, track muxing and automatic episode/dub monitoring.
</p>

<p align="center">
  <a href="https://github.com/cornsnaker/ANDL/tree/feature/range-support-stability">Feature branch</a> ·
  <a href="https://github.com/anidl/multi-downloader-nx">aniDL upstream</a> ·
  <a href="docs/ANIDL_OPTIONS.md">CLI reference</a> ·
  <a href="docs/AUTO_DOWNLOAD.md">Automatic release monitoring</a>
</p>

---

## Overview

ANDL (Telegram display name: **ANILA**) is a Python/Pyrogram bot that runs the [aniDL / multi-downloader-nx](https://github.com/anidl/multi-downloader-nx) CLI for Crunchyroll and HIDIVE. It manages a download queue, post-processes MKV files, supports custom audio/video muxing, and sends completed files or large-file links back through Telegram.

> **Current scope:** manual downloads and an opt-in provider-catalogue monitor are supported. Automatic monitoring begins when the bot receives `/start` or `/auto`; subscriptions and per-episode state persist in SQLite.

## Feature set

| Area | Included |
|---|---|
| Provider downloads | Crunchyroll and HIDIVE through aniDL |
| Queue | Serial processing, progress, ETA, cancellation and task-isolated cleanup |
| Episode selection | Single episodes, ranges, comma-separated lists and specials |
| Audio | Multi-language download and custom audio muxing |
| Subtitles | aniDL subtitle selection, sign extraction and muxing |
| Video | Optional replacement video track with `--vmux` |
| Metadata | AniList cover lookup and filename normalization |
| Delivery | Telegram upload; GoFile link for files beyond Telegram's upload path |
| Access control | Owner, admins and permitted-user list |
| Persistence | SQLite automatic subscriptions and per-episode track state; optional MongoDB download statistics |

## Quick start

### Requirements

- Python 3.12+
- Telegram API ID/hash and a bot token
- A Crunchyroll and/or HIDIVE account authenticated through aniDL
- aniDL CLI and its required media tools: FFmpeg, MKVToolNix and Bento4 `mp4decrypt` (or supported alternative)
- A Widevine or PlayReady CDM supplied by you, where required
- MongoDB is optional; it enables `/stats` and database logging

### Configure

Create `.env` from `example.env`:

```env
API_ID=1234567
API_HASH=your_api_hash
BOT_TOKEN=your_bot_token
OWNER_ID=123456789

# Optional
ADMIN_IDS=222222222,333333333
DB_CHANNEL_ID=-1001234567890
MONGO_URL=mongodb+srv://user:pass@cluster.example.net
VIDEO_DIR=./videos
LOGS_DIR=./logs
CHAPTERS_FILE=./chapters.txt
VMUX_TIMEOUT=900
MAX_QUEUE_SIZE=20
AUTO_DB_PATH=./auto_downloads.sqlite3
AUTO_CHECK_INTERVAL=900
AUTO_CATALOGUE_TIMEOUT=180
```

### Run with Docker

```bash
docker build -t andl .
docker run -it --rm -v andl-config:/app/config --entrypoint ./aniDL andl --service crunchy --auth
# Authenticate HIDIVE too if you use it:
docker run -it --rm -v andl-config:/app/config --entrypoint ./aniDL andl --service hidive --auth

docker run -d --name andl --restart unless-stopped \
  --env-file .env \
  -v andl-config:/app/config \
  -v andl-auto-data:/app/auto-data \
  -e AUTO_DB_PATH=/app/auto-data/auto_downloads.sqlite3 \
  -v andl-widevine:/app/widevine \
  -v andl-playready:/app/playready \
  andl
docker logs -f andl
```

Use a named config volume so the image's default aniDL configuration is not hidden by an empty bind mount.

### Run without Docker

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# Place the aniDL executable and its config/ directory in the project root.
./aniDL --service crunchy --auth
./run.sh
```

## Telegram commands

### Download commands

| Command | Provider / action |
|---|---|
| `/anidl <series_id> [options]` | Crunchyroll |
| `/hidive <series_id> [options]` | HIDIVE |
| `/sign <series_id> [options]` | Download and extract sign/song subtitles |
| `/smux <series_id> [options]` | Sign subtitles plus custom audio muxing |
| `/animux <series_id> [options]` | Custom audio muxing |
| `/queue` | View active and queued tasks |
| `/cancel <task_id>` | Cancel an owned task (admins can cancel any task) |
| `/stats` | MongoDB download statistics |
| `/auto` | Show automatic-monitor commands and current subscriptions |
| `/auto add cr <series_id>` | Monitor a Crunchyroll series (current catalogue is baseline only) |
| `/auto add hd <series_id>` | Monitor a HIDIVE series (current catalogue is baseline only) |
| `/auto list` | List subscriptions in this chat |
| `/auto baseline <id>` | Treat the current catalogue as the baseline for an existing subscription; preserves completed downloads |
| `/auto remove <id>` | Remove a subscription |
| `/auto check` | Check provider catalogues immediately |
| `/gitpull` | Admin-only fast-forward update of the configured Git checkout (clean tree required) |
| `/bash env list` / `get` / `set` | Admin-only restricted `.env` editor; secrets are redacted and changes require restart |
| `/upload widevine` / `/upload playready` | Admin-only private-chat upload into the matching asset folder; existing files are never overwritten |

Owner/admin commands: `/permit`, `/unpermit`, `/broadcast`, `/gitpull`, `/bash` and `/upload`.

`/bash` is intentionally restricted to approved `.env` settings; it does not execute arbitrary shell commands. `/gitpull` only fast-forwards a clean checkout on `feature/range-support-stability` and does not restart the running bot. Set `GIT_UPDATE_DIR` to the actual Git checkout path if it differs from the bot's directory. Uploaded Widevine/PlayReady assets are saved only to their respective folders in the bot project directory.

### Episode selection

aniDL accepts these selectors, which ANDL passes through:

| Selector | Meaning |
|---|---|
| `-e 5` | Episode 5 |
| `-e 1-12` | Episodes 1 through 12 |
| `-e 1,3,5,8` | Selected episodes |
| `-e S1-4` | Specials S1 through S4 |
| `--all` | All episodes in the selected show |
| `--but 5-8` | All except episodes 5 through 8 |

Examples:

```text
/anidl GRDQNQ9VR -e 1-12
/anidl GRDQNQ9VR -e 1,3,5,8
/anidl GRDQNQ9VR -e S1-4
/hidive 12345 -e 1-6
```

### Audio and subtitles

Choose languages that are actually available for the selected provider and episode.

| Provider | Requested audio profile | Subtitle profile |
|---|---|---|
| Crunchyroll | Japanese + English + Hindi when available | All available subtitle languages |
| HIDIVE | Japanese + English when available; Hindi is not requested | All available subtitle languages |

Example CLI options:

```text
# Crunchyroll
--dubLang jpn eng hin --dlsubs all

# HIDIVE
--dubLang jpn eng --dlsubs all
```

A requested language is not a promise that the provider has published it. For Crunchyroll, an episode can therefore be Japanese-only, Japanese/English dual audio, or Japanese/English/Hindi triple audio. The automatic monitor rechecks provider availability and sends a new complete file when a requested English/Hindi dub appears later.

See [aniDL options](docs/ANIDL_OPTIONS.md) for more details.

## Custom muxing

### Replace the video — `--vmux`

```text
/anidl GRDQNQ9VR -e 1 --novids --vmux
```

After the aniDL download, send a replacement video file. The bot uses its video track and keeps the downloaded audio, subtitles, fonts and chapters. Use the Skip button to continue without replacement.

### Audio muxing — `/smux` and `/animux`

Send an audio file/container after the download, select tracks using the inline keyboard, and confirm. Existing audio is retained except where the bot's replacement rule applies to a matching EAC3 track.

## Automatic release monitoring

The intended policy and technical design are documented in **[Automatic release monitoring](docs/AUTO_DOWNLOAD.md)**.

- **Crunchyroll:** Japanese + English + Hindi audio targets; all available subtitles.
- **HIDIVE:** Japanese + English audio targets only; all available subtitles; no Hindi checks.
- The monitor currently checks the authenticated aniDL provider catalogue directly; it does not rely on AniList schedules or assume an episode is available from its broadcast date.
- `/auto add` records the currently visible catalogue as a baseline; it does not download an existing season. Later scans queue newly listed episodes.
- The monitor checks English and Hindi additions on Crunchyroll episodes already delivered by the monitor; HIDIVE checks English only. A dub update is delivered as a new complete file; the earlier Telegram/GoFile delivery remains available.
- Automatic jobs use the same serial download worker as manual jobs. The monitor is opt-in and polls the authenticated aniDL catalogue at a configurable interval.
- Catalogue parsing depends on aniDL's human-readable output format. Check `/auto check` after upgrading aniDL and review the bot log if a provider changes that output.

## Configuration reference

| Variable | Default | Description |
|---|---:|---|
| `API_ID` | — | Telegram API ID (required) |
| `API_HASH` | — | Telegram API hash (required) |
| `BOT_TOKEN` | — | Telegram bot token (required) |
| `OWNER_ID` | — | Owner's Telegram user ID (required) |
| `ADMIN_IDS` | empty | Comma-separated admin IDs |
| `DB_CHANNEL_ID` | unset | Optional channel for download logs |
| `MONGO_URL` | unset | Optional MongoDB connection string |
| `VIDEO_DIR` | `./videos` | Download workspace; only files created or changed by a task are deleted after confirmed Telegram/GoFile delivery. Existing files and undelivered outputs are preserved. |
| `LOGS_DIR` | `./logs` | aniDL logs; only the task's `latest.log` is removed, other logs are retained |
| `CHAPTERS_FILE` | `./chapters.txt` | Optional MKVToolNix chapters file |
| `VMUX_TIMEOUT` | `900` | Seconds to wait for replacement video |
| `MAX_QUEUE_SIZE` | `20` | Maximum active + queued tasks |
| `AUTO_DB_PATH` | `./auto_downloads.sqlite3` | SQLite database for subscriptions and episode/dub state |
| `AUTO_CHECK_INTERVAL` | `900` | Seconds between provider catalogue checks (minimum 300 seconds) |
| `AUTO_CATALOGUE_TIMEOUT` | `180` | Timeout in seconds for each aniDL catalogue query |
| `GIT_UPDATE_DIR` | bot directory | Optional path to the Git checkout updated by `/gitpull` |

aniDL defaults live in `config/cli-defaults.yml`; output paths are configured in `config/dir-path.yml`.

## Project layout

```text
ANDL/
├── bot.py
├── progress_utils.py
├── auto_download.py
├── requirements.txt
├── Dockerfile
├── run.sh
├── example.env
└── docs/
    ├── ANIDL_OPTIONS.md
    └── AUTO_DOWNLOAD.md
```

Runtime files such as `.env`, `config/`, `widevine/`, `playready/`, `videos/`, `logs/` and the Pyrogram session should not be committed. Docker deployments should use persistent writable volumes for `/app/widevine` and `/app/playready` so the Telegram `/upload` command can save assets there. The Docker build uses a `.dockerignore` file and runs the bot as a non-root user.

## Troubleshooting

| Symptom | What to check |
|---|---|
| `aniDL not found` | Ensure the executable is in the project root and executable. |
| Authentication failure | Run aniDL's `--auth` command using the same config volume as the bot. |
| Missing CDM | Supply your own valid CDM files in `widevine/` or the supported PlayReady location. |
| No MKV output | Review the Telegram error and `config/dir-path.yml`. |
| `/stats` unavailable | Configure `MONGO_URL`. |
| DB-channel logs missing | Verify `DB_CHANNEL_ID` and bot admin permissions. |
| Large file not sent in Telegram | The bot uses its GoFile fallback; start a private chat with the bot first. |

## Security notes

- Never commit `.env`, account sessions, CDM files, cookies or provider tokens.
- Keep the Docker build context small with `.dockerignore`.
- Keep the bot owner/admin list restricted.
- Run the container with the supplied non-root user.
- Use strong host firewall rules and keep the host and image dependencies updated.

## Changes in this branch

- Added episode range, list and special-episode guidance.
- Added provider-specific language profiles: Crunchyroll `jpn/eng/hin`; HIDIVE `jpn/eng`.
- Added a dedicated automatic-release design document describing calendar discovery, provider-side availability checks, dub-delay retries and per-episode state.
- Improved the README structure, quick-start instructions, configuration tables and security guidance.
- Retained the earlier queue, task-ownership, timeout, filename and Docker hardening changes.

## Upstream references

- [aniDL / multi-downloader-nx](https://github.com/anidl/multi-downloader-nx)
- [aniDL CLI documentation](https://github.com/anidl/multi-downloader-nx/blob/master/docs/DOCUMENTATION.md)
- [AniList API documentation](https://docs.anilist.co/)
- [Tsuzuki anime release calendar API](https://tsuzuki.top/api/)

## Legal notice

ANDL is an independent project and is not affiliated with Crunchyroll or HIDIVE. Use it only with accounts and content you are authorized to access. Provider terms and local copyright law may restrict downloading or offline copying. You are responsible for your use of the software.
