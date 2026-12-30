# Automatic release monitoring — design and provider policy

> **Implementation status:** design/documentation only in this branch. The Telegram bot does not yet run a scheduled monitor or automatically download releases. This document defines the behavior for the next implementation so the release calendar is not confused with verified provider availability.

## Provider language policy

| Provider | Audio languages to monitor | Subtitles |
|---|---|---|
| Crunchyroll | Japanese, English and Hindi | Every subtitle language exposed for the episode |
| HIDIVE | Japanese and English only | Every subtitle language exposed for the episode |

HIDIVE Hindi is deliberately excluded from the policy. The monitor must not query, request or retry Hindi audio for HIDIVE.

### Expected audio outcomes

- Crunchyroll: Japanese only, Japanese + English, Japanese + Hindi, English + Hindi, or Japanese + English + Hindi, depending on the tracks actually offered for that episode.
- HIDIVE: Japanese only, English only, or Japanese + English, depending on availability.
- Missing tracks are not errors to report as permanent failures. They remain pending and are checked again.
- All available subtitle languages are requested independently of the audio selection. The provider may not offer every subtitle language on every episode.

## Recommended release-calendar source

Use [Tsuzuki's release-calendar API](https://tsuzuki.top/api/) as the primary schedule hint. Its documentation describes Japanese broadcast, subtitled simulcast and English-dub release variants, with corrections for delays and broadcast breaks. It is based on AniList data and requires visible attribution to both AniList and Tsuzuki when used in a public project.

Use the [AniList AiringSchedule API](https://docs.anilist.co/reference/object/airingschedule) as a fallback for Japanese broadcast dates and episode numbering. AniList explicitly guarantees only that future airing data is aimed to be present and accurate; it is not a provider upload calendar.

**Neither calendar proves that a particular Crunchyroll/HIDIVE episode or language track is available to the authenticated account or region.** The final availability check must use the provider catalogue through the installed aniDL integration. Calendar data must never directly trigger an unverified download.

## Monitoring workflow

1. **Series registration:** store provider, provider series/season ID, AniList media ID, title, enabled flag and the requested language policy.
2. **Calendar discovery:** ingest upcoming episode schedule entries and map them to the registered series.
3. **Provider verification:** query the authenticated provider catalogue for the exact episode and available audio/subtitle locales.
4. **Language diff:** compare the provider's available tracks with the local episode manifest. Only missing audio/subtitle tracks should be scheduled.
5. **Download:** invoke aniDL for the exact provider episode and the confirmed track set. Do not pass Hindi to HIDIVE.
6. **Mux/update:** preserve the existing good file until the new output has been validated; then replace/update atomically.
7. **Retry:** keep missing language tracks pending and retry after provider delays, transient errors or rate limits.
8. **Notify:** send a Telegram event when a new episode is detected, a dub becomes available, a download completes or repeated failures need attention.

## Delay handling and India time

All schedule timestamps should be stored in UTC and displayed using the configured timezone `Asia/Kolkata`.

For HIDIVE, use **10:00 PM IST** as the user's expected dub-release window, not as a guarantee or a release timestamp supplied by HIDIVE. A proposed check policy is:

- Start the expected-window check shortly before 10:00 PM IST.
- Poll at a modest interval during the first window.
- Back off after the initial window and continue retrying later that night and on subsequent days.
- Treat HTTP errors, authentication failures, rate limits and missing tracks as different states.

The schedule should be configurable; do not hard-code a permanent assumption that every HIDIVE title releases its dub at exactly 10:00 PM.

## State and duplicate prevention

The monitor needs persistent state (SQLite is sufficient for a single bot instance) keyed by provider + provider episode ID. Track each language independently:

| Field | Purpose |
|---|---|
| `provider` | `crunchy` or `hidive` |
| `series_id` / `season_id` | Provider catalogue identifiers |
| `episode_id` / `episode_number` | Exact provider episode |
| `available_audio` | Latest confirmed audio locales |
| `available_subtitles` | Latest confirmed subtitle locales |
| `downloaded_audio` | Successfully muxed audio locales |
| `downloaded_subtitles` | Successfully stored subtitle locales |
| `status` | pending, downloading, complete, retry or failed |
| `last_checked_at` | Last provider check timestamp |
| `last_error` | Sanitized diagnostic, without credentials |

A later English or Hindi dub should enqueue only the missing language update. Do not redownload the entire season. Do not delete or replace a valid existing MKV until the replacement has passed validation.

## Planned Telegram controls

The intended controls are:

- `/auto` — show automatic-monitor status
- `/auto_add` — register a provider series and its AniList mapping
- `/auto_remove` — stop monitoring a series
- `/auto_list` — list monitored shows
- `/auto_status` — show pending episodes and missing dubs/subtitles
- `/auto_check` — request a manual availability check
- `/auto_settings` — show monitoring intervals and language policy

These commands are design targets and are not registered in the current bot.

## Implementation notes

- Keep the calendar adapter separate from provider adapters.
- Treat provider catalogue results as authoritative for actual availability.
- Reuse aniDL for provider authentication and downloads; do not embed provider credentials in source code.
- Use bounded polling, exponential backoff and provider-friendly request intervals.
- Store only IDs, language states and file paths; never store raw account passwords or tokens in the monitor database.
- Make monitor startup optional and safe for multiple bot instances (single-worker lock or database lease).
- Keep logs useful but redact authorization headers, cookies and signed media URLs.

## References

- [Tsuzuki API documentation](https://tsuzuki.top/api/)
- [AniList AiringSchedule object](https://docs.anilist.co/reference/object/airingschedule)
- [aniDL CLI documentation](https://github.com/anidl/multi-downloader-nx/blob/master/docs/DOCUMENTATION.md)
- [mdnx-auto-dl](https://github.com/HyperNylium/mdnx-auto-dl) — a separate orchestrator that demonstrates persistent per-episode state, delayed dub/sub monitoring and retry behavior. It is a reference project, not a runtime dependency of ANDL.
