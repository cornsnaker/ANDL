# ANDL

A Telegram bot that downloads anime episodes from **Crunchyroll** and **HIDIVE** with the
[aniDL CLI](https://github.com/cornsnaker/multi-downloader-nx) (multi-downloader-nx), post-processes
them (renaming, cover art, sign subtitles, audio/video muxing, chapters) and uploads the result
back to the chat.

The bot introduces itself as **ANILA** in Telegram.

---

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Commands](#commands)
- [Bot flags](#bot-flags)
- [aniDL episode ranges and options](#commands)
- [Requirements](#requirements)
- [Configuration](#configuration)
- [Running with Docker](#running-with-docker)
- [Running without Docker](#running-without-docker)
- [Project structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Disclaimer](#disclaimer)

---

## Features

- **Queue-based downloads.** Requests are processed one at a time, with live progress, an ETA and a cancel button.
- **Automatic naming.** Files are parsed with [anitopy](https://github.com/igorcmoura/anitopy) and renamed to
  `[CR] Title - S01E05 [1080p].mkv` (or `[HD]` for HIDIVE).
- **Cover thumbnails.** The bot fetches cover art from [AniList](https://anilist.co) and uses it as the Telegram thumbnail.
- **Sign subtitles** (`/sign`, `/smux`). The bot pulls the signs and songs out of the full subtitle track and adds them as
  the default `English Sign` track. Both `.ass` files are also sent to the chat for review.
- **Audio muxing** (`/smux`, `/animux`). You send an audio file or container and choose which tracks to add.
  An EAC3 track replaces an existing track in the same language.
- **Video muxing** (`--vmux`). You send your own video file and the bot replaces the downloaded video track, keeping
  audio, subtitles, fonts and chapters.
- **Chapters.** If `chapters.txt` exists, it is muxed into every file.
- **Large files.** Files over 2 GB are uploaded to [GoFile](https://gofile.io) and the link is sent by DM.
- **Access control.** Owner, admins and a permitted-users list.
- **Logging.** Downloads are logged to a Telegram channel and/or MongoDB, and `/stats` reads from MongoDB.

---

## How it works

```
/anidl GRDQNQ9VR -e 1
        │
        ▼
   download queue ──► ./aniDL --service crunchy --srz GRDQNQ9VR -e 1
                              │  (log tailed for live progress)
                              ▼
                     rename + AniList cover
                              │
              ┌───────────────┼──────────────────┐
              ▼               ▼                  ▼
        sign subs        video mux          audio mux
     (/sign, /smux)      (--vmux)       (/smux, /animux)
              └───────────────┼──────────────────┘
                              ▼
                     chapters (optional)
                              │
                 ≤ 2 GB ──────┴────── > 2 GB
                   ▼                    ▼
            Telegram upload       GoFile + DM link
                              │
                              ▼
               log to DB channel / MongoDB, clean up
```

---

## Commands

### Downloads

| Command | What it does |
| --- | --- |
| `/anidl <series_id> [options]` | Download from Crunchyroll. |
| `/hidive <id> [options]` | Download from HIDIVE (adds `--hidive` for you). |
| `/sign <series_id> [options]` | Download and add a sign-subtitle track. |
| `/smux <series_id> [options]` | Sign subtitles plus audio muxing. |
| `/animux <series_id> [options]` | Audio muxing without sign subtitles. |

`[options]` are passed through to aniDL. The ones you'll use most:

| Option | Meaning |
| --- | --- |
| `-e 1-12` | Download episodes 1 through 12 |
| `-e 1,3,5` | Download selected episodes |
| `-e S1-4` | Download special episodes S1 through S4 |
| `--all` | Download every episode in the selected show |
| `--but 5-8` | Download everything except episodes 5 through 8 |
| `-q 0` | Quality level, `0` = best available |
| `--dubLang jpn eng` | Audio languages to download |
| `--allDubs` | Download all available dubs |
| `--dlsubs en hi` | Download selected subtitle languages |
| `--novids` | Skip the video (useful with `--vmux`) |

**Episode selection examples** (the values after `-e` are passed directly to aniDL):

```text
/anidl GRDQNQ9VR -e 1-12
/anidl GRDQNQ9VR -e 1,3,5,8
/anidl GRDQNQ9VR -e S1-4
/hidive 12345 -e 1-6
```

The same range syntax works with `/sign`, `/smux` and `/animux`. `--but` excludes the specified episode selection;
`--all` selects the whole show. Special-episode selection uses the `S` prefix shown above.

See [ANIDL_OPTIONS.md](docs/ANIDL_OPTIONS.md) for a practical option reference and the
[upstream aniDL documentation](https://github.com/anidl/multi-downloader-nx/blob/master/docs/DOCUMENTATION.md)
for the complete, version-specific CLI reference. If the first argument starts with `-`, the whole argument string
is passed to aniDL, for example `/anidl --service crunchy --srz GRDQNQ9VR -e 1`.

### Queue and info

| Command | Who | What it does |
| --- | --- | --- |
| `/start`, `/help` | Permitted | Menu and command reference |
| `/queue` | Permitted | Show queued and running tasks |
| `/cancel <task_id>` | Permitted | Cancel a task |
| `/stats` | Permitted | Download statistics (needs MongoDB) |
| `/permit <user_id>` | Owner/Admin | Allow a user |
| `/unpermit <user_id>` | Owner/Admin | Remove a user |
| `/broadcast <message>` | Owner/Admin | Message every owner, admin and permitted user |

---

## Bot flags

These flags are handled by the bot and removed before the command reaches aniDL. You can put them anywhere in the command.

### `--vmux`: replace the video with your own file

Use this when the download doesn't have the video you want, for example when the high-bitrate 1080p stream
isn't available.

```text
/anidl GRDQNQ9VR -e 1 --novids --vmux
```

1. aniDL downloads the episode. With `--novids` it downloads audio and subtitles only.
2. The bot asks for a video file (`.mkv`, `.mp4`, `.m4v`, `.ts`, `.webm`, `.avi`, `.mov`, `.h264`, `.h265`, `.hevc`, up to 2 GB).
3. Only the **video** track is taken from your file. Audio, subtitles, fonts, cover and chapters stay from the download.
4. The bot warns you if the two lengths differ by more than 2 seconds, and updates the resolution in the file name.

Tap **Skip** to continue without a new video. The bot waits `VMUX_TIMEOUT` seconds (15 minutes by default).
`--vmux` works with every download command. With `/smux` and `/animux`, the video is muxed first and the audio step follows.

### `--ontop`: wider sign detection

```text
/sign GRDQNQ9VR -e 1 --ontop
```

Also treats lines with the `On Top` style as signs. It switches itself off when the subtitle marks signs with the
`Sign` actor name.

---

## Requirements

| Requirement | Notes |
| --- | --- |
| Telegram API credentials | `API_ID` / `API_HASH` from [my.telegram.org](https://my.telegram.org) |
| Bot token | From [@BotFather](https://t.me/BotFather) |
| Crunchyroll / HIDIVE account | Logged in once through `aniDL --auth` |
| Widevine or PlayReady CDM | A `.wvd` file, or a `.bin` + `.pem` pair, placed in `widevine/`. They are **not** included. |
| MongoDB (optional) | Needed for `/stats` and database logging |

The Docker image installs everything else: Python 3.12, ffmpeg, MKVToolNix, Bento4 `mp4decrypt` and aniDL 1.1.7.

---

## Configuration

Create a `.env` file (or pass the variables with `--env-file`):

```env
# Required
API_ID=1234567
API_HASH=0123456789abcdef0123456789abcdef
BOT_TOKEN=123456:ABC-DEF...
OWNER_ID=111111111

# Optional
ADMIN_IDS=222222222,333333333
DB_CHANNEL_ID=-1001234567890
MONGO_URL=mongodb+srv://user:pass@cluster.example.net
VIDEO_DIR=./videos
LOGS_DIR=./logs
CHAPTERS_FILE=./chapters.txt
VMUX_TIMEOUT=900
MAX_QUEUE_SIZE=20
```

| Variable | Default | Description |
| --- | --- | --- |
| `API_ID` | — | Telegram API ID (required) |
| `API_HASH` | — | Telegram API hash (required) |
| `BOT_TOKEN` | — | Bot token (required) |
| `OWNER_ID` | — | Telegram user ID of the owner (required) |
| `ADMIN_IDS` | empty | Comma-separated admin user IDs |
| `DB_CHANNEL_ID` | unset | Channel that receives download logs. The bot must be an admin there. |
| `MONGO_URL` | unset | MongoDB connection string. Without it, `/stats` is disabled. |
| `VIDEO_DIR` | `./videos` | Working directory for downloads. **It is emptied after every task.** |
| `LOGS_DIR` | `./logs` | aniDL log output. It is emptied after every task. |
| `CHAPTERS_FILE` | `./chapters.txt` | Optional MKVToolNix chapters file muxed into every upload |
| `VMUX_TIMEOUT` | `900` | Seconds to wait for a `--vmux` video file |
| `MAX_QUEUE_SIZE` | `20` | Maximum number of active and queued download tasks |

aniDL's own defaults (quality, dub and subtitle languages, file-name template) are in `config/cli-defaults.yml`.
Keep the `videos/` output path in `config/dir-path.yml` as it is, because the bot looks for the finished `.mkv` there.

> **Keep secrets out of the image.** `COPY . .` copies everything in the build context, including `.env`.
> Add `.env`, `widevine/` and `*.session` to a `.dockerignore` file, and pass secrets at runtime.

---

## Running with Docker

### 1. Build

```bash
docker build -t andl .
```

The build downloads aniDL and checks its SHA-256. To use another release, override `ANIDL_URL` and `ANIDL_SHA256`:

```bash
docker build -t andl \
  --build-arg ANIDL_URL=https://github.com/cornsnaker/multi-downloader-nx/releases/download/<tag>/multi-downloader-nx-linux-x64-cli.7z \
  --build-arg ANIDL_SHA256=<sha256> .
```

### 2. Log in to aniDL (once)

Use a **named volume** for `config/`. Docker fills an empty named volume with the image's default config files,
but an empty bind mount would hide them.

```bash
docker run -it --rm \
  -v andl-config:/app/config \
  --entrypoint ./aniDL andl --service crunchy --auth
```

Repeat with `--service hidive` if you use HIDIVE.

### 3. Run

```bash
docker run -d --name andl --restart unless-stopped \
  --env-file .env \
  -v andl-config:/app/config \
  -v "$PWD/widevine:/app/widevine:ro" \
  andl
```

To add chapters, mount the file: `-v "$PWD/chapters.txt:/app/chapters.txt:ro"`.

Follow the logs:

```bash
docker logs -f andl
```

> `permitted_users.txt` and the Pyrogram session are written inside the container.
> Mount them if you want them to survive a rebuild.

---

## Running without Docker

You need Python 3.12+, `ffmpeg`/`ffprobe`, `mkvmerge` and `mp4decrypt` on your `PATH`.

```bash
# 1. Get aniDL into the project folder
curl -LO https://github.com/cornsnaker/multi-downloader-nx/releases/download/1.1.7/multi-downloader-nx-linux-x64-cli.7z
7z x multi-downloader-nx-linux-x64-cli.7z
cp -r multi-downloader-nx-linux-x64-cli/{aniDL,config,widevine,playready,package.json} .
chmod +x aniDL

# 2. Install Python dependencies
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 3. Log in, then start the bot
./aniDL --service crunchy --auth
./run.sh
```

---

## Project structure

```
ANDL/
├── bot.py              # Bot: commands, queue, download/mux/upload pipeline
├── progress_utils.py   # Progress bar and Unicode text styling
├── requirements.txt    # Python dependencies
├── Dockerfile          # Image with ffmpeg, MKVToolNix, Bento4 and aniDL
└── run.sh              # Entrypoint: checks for ./aniDL, starts the bot
```

Created at runtime: `aniDL`, `config/`, `widevine/`, `videos/`, `logs/`, `permitted_users.txt`, `anime_bot.session`.

---

## Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `aniDL not found` at startup | The image was built without aniDL. Rebuild it, or install aniDL as shown in [Running without Docker](#running-without-docker). |
| Download fails right away | aniDL isn't logged in. Run the `--auth` step against the same `config` volume. |
| `No valid Widevine or PlayReady CDM detected` | The CDM files in `widevine/` are missing or corrupted. |
| `No .mkv files found` | aniDL wrote no `.mkv` to `videos/`. Check the error the bot posted and `config/dir-path.yml`. |
| `--vmux` result out of sync | Your video's length or start offset differs from the download. Use a source cut from the same release. |
| `/stats` says database not connected | Set `MONGO_URL`. |
| DB-channel logs missing | Check `DB_CHANNEL_ID` (starts with `-100`) and that the bot is an admin in the channel. |
| File over 2 GB isn't sent to Telegram | That's expected: the bot uploads it to GoFile and DMs you the link. Start a private chat with the bot first. |

---

## Disclaimer

This project is for personal use with accounts and content you're entitled to access. Respect the terms of service
of Crunchyroll, HIDIVE and Telegram, and the copyright law where you live. You're responsible for how you use it.
