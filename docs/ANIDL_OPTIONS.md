# aniDL options used by ANILA

ANILA passes aniDL CLI options through to the downloader. The bot-specific flags
(`--vmux` and `--ontop`) are handled by the Telegram bot; the options below
belong to aniDL itself. Check the upstream documentation for options added or
changed by newer aniDL releases.

Upstream reference:
https://github.com/anidl/multi-downloader-nx/blob/master/docs/DOCUMENTATION.md

## Episode ranges and selections

Use `-e` or `--episode` to select episodes:

| Input | Meaning |
| --- | --- |
| `-e 5` | One episode |
| `-e 1-12` | A continuous range, episodes 1 through 12 |
| `-e 1,3,5,8` | A comma-separated selection |
| `-e S1-4` | Specials S1 through S4 |
| `--all` | Every episode in the selected show |
| `--but 5-8` | Everything except episodes 5 through 8 |

Examples for the supported bot commands:

```text
/anidl GRDQNQ9VR -e 1-12
/anidl GRDQNQ9VR -e 1,3,5,8
/anidl GRDQNQ9VR -e S1-4
/hidive 12345 -e 1-6
/sign GRDQNQ9VR -e 1-12
/smux GRDQNQ9VR -e 1-12
/animux GRDQNQ9VR -e 1-12
```

For HIDIVE, the bot adds the `--hidive` service flag. The range syntax itself is
handled by aniDL. Do not combine `--all` with an explicit `-e` selection unless
you specifically intend aniDL's documented exclusion/selection behavior.

## Common quality, language and subtitle options

| Option | Purpose |
| --- | --- |
| `-q 0` | Use the maximum available quality |
| `--dubLang jpn eng hin` | Select audio languages |
| `--allDubs` | Download every available dub |
| `--dlsubs en hi` | Download selected subtitle languages |
| `--hslang en` | Select a hard-subtitle language (Crunchyroll) |
| `--dlFonts` | Download subtitle fonts (Crunchyroll) |
| `--chapters` | Fetch chapters where supported |
| `--noaudio` | Skip audio |
| `--nosubs` | Skip subtitles |
| `--novids` | Skip video |
| `--dlVideoOnce` | Reuse the best video for multi-language downloads (Crunchyroll) |

Language tags depend on the service and the available tracks. Refer to the
upstream documentation for the supported values.

## Download performance and playback endpoints

| Option | Purpose |
| --- | --- |
| `--partsize 10` | Number of download parts to fetch concurrently |
| `--timeout 15000` | Request timeout in milliseconds |
| `--waittime 1000` | Wait between downloads in milliseconds |
| `--vstream androidtv` | Select Crunchyroll video endpoint |
| `--astream android` | Select Crunchyroll audio endpoint |
| `-x 1` | Select downloader server |
| `--proxy http://127.0.0.1:1080` | Use a proxy for geo-related endpoints |

Increase part count gradually and test your connection/provider. A proxy is not
automatically used for every request; `--proxyAll` changes that behavior and
is discouraged by upstream documentation.

## Muxing and output options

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

## Bot-specific flags

- `--vmux`: ANILA asks you for a replacement video file after aniDL finishes.
- `--ontop`: Used by `/sign` and `/smux` to include additional sign subtitle styles.

These are not aniDL CLI flags; ANILA removes them before starting aniDL.

## Important

Options can differ between aniDL versions and services. This reference follows the
upstream documentation linked above; consult that page before using less common
flags. Only use the downloader with content and accounts you are authorized to access.
