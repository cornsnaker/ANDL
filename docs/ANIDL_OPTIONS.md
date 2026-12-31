# aniDL options used by ANILA

ANILA passes aniDL CLI options through to the downloader. The bot-specific flags
(`--vmux` and `--ontop`) are handled by the Telegram bot; the options below
belong to aniDL itself. Check the upstream documentation for options added or
changed by newer aniDL releases.

Upstream reference:
https://github.com/anidl/multi-downloader-nx/blob/master/docs/DOCUMENTATION.md

## Episode ranges and selections

| Input | Meaning |
| --- | --- |
| `-e 5` | One episode |
| `-e 1-12` | A continuous range, episodes 1 through 12 |
| `-e 1,3,5,8` | A comma-separated selection |
| `-e S1-4` | Specials S1 through S4 |
| `--all` | Every episode in the selected show |
| `--but 5-8` | Everything except episodes 5 through 8 |

Examples:

```text
/anidl GRDQNQ9VR -e 1-12
/anidl GRDQNQ9VR -e 1,3,5,8
/anidl GRDQNQ9VR -e S1-4
/hidive 12345 -e 1-6
/sign GRDQNQ9VR -e 1-12
/smux GRDQNQ9VR -e 1-12
/animux GRDQNQ9VR -e 1-12
```

The bot adds the HIDIVE service flag for `/hidive`. Range parsing is handled by aniDL.

## Provider language profiles

The following are the requested ANDL automation profiles, not a guarantee that a provider has every track on every episode.

| Provider | Audio request | Subtitle request |
| --- | --- | --- |
| Crunchyroll | `--dubLang jpn eng hin` | `--dlsubs all` |
| HIDIVE | `--dubLang jpn eng` | `--dlsubs all` |

HIDIVE Hindi is intentionally excluded. For Crunchyroll, Hindi and English dubs may arrive later than Japanese; the automatic-release design calls for per-language availability checks and retries. The automatic monitor checks provider catalogue output and queues new episodes or later English/Hindi dub updates.

aniDL's documented language identifiers include `jpn`, `eng` and `hin`; subtitle language identifiers include `all`, `en`, `hi`, `ja` and other provider-supported values. The actual available tracks are determined by the provider and episode.

## Common quality, subtitle and performance options

| Option | Purpose |
| --- | --- |
| `-q 0` | Use the maximum available quality |
| `--dlsubs all` | Request all subtitle languages exposed by the service |
| `--dlsubs en hi ja` | Request selected subtitle languages |
| `--hslang hi` | Select a Crunchyroll hard-subtitle language |
| `--dlFonts` | Download Crunchyroll subtitle fonts |
| `--chapters` | Fetch chapters where supported |
| `--noaudio` | Skip audio |
| `--nosubs` | Skip subtitles |
| `--novids` | Skip video |
| `--dlVideoOnce` | Reuse the best video for multi-language downloads (Crunchyroll) |

## Search and metadata options

| Option | Purpose |
| --- | --- |
| `--search "title"` | Search a provider catalogue |
| `--search-type series` | Search Crunchyroll series listings |
| `--new` | Get the last-updated series list |
| `--show-raw ID` | Get raw Crunchyroll show data |
| `--season-raw ID` | Get raw Crunchyroll season data |
| `--raw` / `--rawoutput path` | Raw API output where supported; documented as work in progress |

## Download performance

| Option | Purpose |
| --- | --- |
| `--partsize 10` | Number of download parts to fetch concurrently |
| `--timeout 15000` | Request timeout in milliseconds |
| `--waittime 1000` | Wait between downloads in milliseconds |
| `--vstream androidtv` | Select Crunchyroll video endpoint |
| `--astream android` | Select Crunchyroll audio endpoint |
| `-x 1` | Select downloader server |
| `--proxy http://127.0.0.1:1080` | Use a proxy for geo-related endpoints |

## Muxing and output

| Option | Purpose |
| --- | --- |
| `--mp4` | Produce MP4 output instead of MKV |
| `--keepAllVideos` | Keep all video tracks during merge |
| `--syncTiming` | Experimental audio/subtitle timing sync for multi-dub downloads |
| `--skipmux` | Skip muxing |
| `--skipSubMux` | Skip subtitle muxing |
| `--nocleanup` | Keep intermediate audio, subtitle and video files |
| `--forceMuxer mkvmerge` | Choose the muxer |
| `--defaultAudio eng` | Set the default audio track |
| `--defaultSub eng` | Set the default subtitle track |

## Archive options

| Option | Purpose |
| --- | --- |
| `--addArchive` | Add the selected series/season to aniDL's archive |
| `--downloadArchive` | Download archived shows |

Archive behavior is managed by aniDL. It is not a substitute for ANDL's planned
per-episode/per-language state tracking.

## Bot-specific flags

- `--vmux`: ANILA asks you for a replacement video file after aniDL finishes.
- `--ontop`: Used by `/sign` and `/smux` to include additional sign subtitle styles.

These are not aniDL CLI flags; ANILA removes them before starting aniDL.

## Important

Options can differ between aniDL versions and services. This reference follows
the upstream documentation; consult that page before using less common flags.
Only use the downloader with content and accounts you are authorized to access.
