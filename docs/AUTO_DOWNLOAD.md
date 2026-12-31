# Automatic episode and dub monitoring

> **Implementation status:** implemented in `bot.py` and `auto_download.py`. It uses the installed aniDL CLI for authenticated provider-catalogue checks and SQLite for persistent subscription and episode state.

## Telegram commands

| Command | Action |
|---|---|
| `/auto` | Show usage and subscriptions in this chat |
| `/auto add cr SERIES_ID` | Add a Crunchyroll series |
| `/auto add hd SERIES_ID` | Add a HIDIVE series |
| `/auto list` | List subscriptions in this chat |
| `/auto remove ID` | Remove a subscription created in this chat |
| `/auto check` | Run a provider-catalogue check immediately |

Only permitted bot users can manage automatic subscriptions. A subscription belongs to the Telegram chat where it was created and sends its automatic downloads to that chat.

## First-scan and release behavior

1. Adding a show queries the authenticated aniDL catalogue.
2. Every episode already visible in that catalogue is recorded as the baseline. **The bot does not bulk-download the back catalogue.**
3. Later scans compare the catalogue with the persistent episode manifest.
4. Newly listed episodes are queued individually through the existing serial download worker.
5. The monitor compares available audio tracks for episodes it previously delivered. A newly available requested dub triggers a new complete episode download and delivery.
6. Failed or queue-full jobs return to a pending state and can be retried on a later scan.

A dub update is currently delivered as a new complete file. It does not modify a previously delivered Telegram document or attempt a risky in-place MKV rewrite. The earlier Telegram/GoFile delivery remains intact.

## Provider language policy

| Provider | Requested audio | Later-dub checks | Subtitles |
|---|---|---|---|
| Crunchyroll | Japanese, English, Hindi | English and Hindi | All available |
| HIDIVE | Japanese, English | English only | All available |

The bot requests the configured languages, but aniDL can only download tracks the authenticated account and region can access. HIDIVE Hindi is deliberately excluded.

## Persistence and configuration

SQLite is built into Python; no extra database package is required.

| Variable | Default | Purpose |
|---|---|---|
| `AUTO_DB_PATH` | `./auto_downloads.sqlite3` | Subscription and episode-state database |
| `AUTO_CHECK_INTERVAL` | `900` | Poll interval in seconds; values below 300 are raised to 300 |
| `AUTO_CATALOGUE_TIMEOUT` | `180` | Per-series catalogue query timeout in seconds |
| `MAX_QUEUE_SIZE` | `20` | Shared manual/automatic queue limit |

Keep the SQLite database on persistent storage and back it up with the bot's configuration. Do not delete it when updating the bot if subscriptions should survive.

The monitor starts when the bot receives `/start` or `/auto`, and then checks subscriptions in the background. The subscription database persists across restarts.

## Safe file cleanup

The manual and automatic download paths share the same serial worker. Each task snapshots the files present before its download and tracks only files it creates or changes. It deletes those task-owned outputs only after Telegram delivery or a successful GoFile upload is confirmed.

- Files that existed before the task are never swept up.
- Failed or interrupted deliveries leave their output files in `VIDEO_DIR` for recovery.
- The task removes only its own `latest.log`; it does not wipe the entire logs directory.
- A generated filename collision is avoided rather than overwriting an older download.

## Operational notes and limitations

- The provider catalogue is the authority for whether an episode or dub is available. AniList or release-calendar data is not used as proof of provider availability.
- aniDL's human-readable catalogue output is parsed by `auto_download.py`. If upstream changes its output format, checks may fail safely and be visible in the bot log; no episode should be considered downloaded unless its delivery succeeds.
- A catalogue query is run once per subscription per polling interval. Keep the interval at a provider-friendly value; the default is 15 minutes.
- The monitor is designed for one running bot instance using a given SQLite database. Do not run multiple bot replicas against the same subscription database.
- The first subscription scan is baseline-only by design. If a title already has episodes you want, use the manual `/anidl` or `/hidive` command for those episodes.
- The bot does not store provider passwords in the monitor database. Authentication remains managed by aniDL's own config/session.

## Reference architecture

The persistent episode queue, provider-catalogue track comparison and retry approach are informed by [HyperNylium/mdnx-auto-dl](https://github.com/HyperNylium/mdnx-auto-dl). ANDL uses its own Pyrogram queue, SQLite state and aniDL integration; it does not import or run that project.
