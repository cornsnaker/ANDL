"""Persistent provider-catalogue state for ANILA automatic episode monitoring.

The first scan of a subscription is a baseline: existing episodes are not bulk
downloaded. Later scans queue newly published episodes and re-queue an episode
when a requested English/Hindi audio track appears after its previous delivery.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
from typing import Any

DB_PATH = os.getenv("AUTO_DB_PATH", "./auto_downloads.sqlite3")
CHECK_INTERVAL = max(300, int(os.getenv("AUTO_CHECK_INTERVAL", "900")))
CATALOGUE_TIMEOUT = max(30, int(os.getenv("AUTO_CATALOGUE_TIMEOUT", "180")))

CR_SERIES = re.compile(r"^\[Z:(?P<id>\w+)\]\s+(?P<title>.+?)\s+\(Seasons:", re.I)
CR_SEASON = re.compile(r"^\[S:(?P<id>\w+)\]\s+(?P<title>.+?)\s+\(Season:\s*(?P<number>\d+)\)", re.I)
CR_EPISODE = re.compile(r"^\[(?P<kind>E|S)(?P<number>\d+)\]\s+(?P<title>.+)$", re.I)
HD_SERIES = re.compile(r"^\[Z\.(?P<id>\d+)\]\s+(?P<title>.+?)\s+\(\d+\s+Seasons?\)", re.I)
HD_SEASON = re.compile(r"^\[S\.(?P<id>\d+)\]\s+Season\s+(?P<number>\d+)[^()]*\s+\((?P<count>\d+)\s+(?:Episodes?|Eps?)\)", re.I)
HD_SPECIAL_SEASON = re.compile(r"^\[S\.\d+\]\s+(?:Season\s+\d+\s+)?(?:OVA|OAD|ONA|Specials?|Recap|Compilation|Summary|Movie|Film)\s*\(\d+\s+(?:Episodes?|Eps?)\)", re.I)
HD_EPISODE = re.compile(r"^\[E\.(?P<id>\d+)\]\s+(?P<title>.+)$", re.I)
HD_FLAT = re.compile(r"^\[S(?P<season>\d{1,3})\s*E(?P<number>\d{1,4}(?:\.\d+)?)\]", re.I)
SPECIAL = re.compile(r"\b(OVA|OAD|ONA|specials?|recap|compilation|summary|movie|film)\b", re.I)
UNRELEASED = re.compile(r"^\s*(coming|tba|tbd|available\s+on|premieres?|releasing)\b", re.I)

LANGUAGES = {
    "japanese": "jpn", "jpn": "jpn", "english": "eng", "english (us)": "eng",
    "eng": "eng", "hindi": "hin", "hin": "hin",
}

def _connect() -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

def init_db() -> None:
    with _connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            service TEXT NOT NULL,
            series_id TEXT NOT NULL,
            title TEXT NOT NULL,
            chat_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            created_at REAL NOT NULL,
            last_checked REAL,
            UNIQUE(service, series_id, chat_id)
        );
        CREATE TABLE IF NOT EXISTS episodes (
            subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
            season_id TEXT NOT NULL,
            season_number TEXT NOT NULL,
            episode_number TEXT NOT NULL,
            title TEXT NOT NULL,
            available_dubs TEXT NOT NULL DEFAULT '[]',
            downloaded_dubs TEXT NOT NULL DEFAULT '[]',
            state TEXT NOT NULL DEFAULT 'baseline',
            last_checked REAL NOT NULL,
            PRIMARY KEY(subscription_id, season_id, episode_number)
        );
        CREATE INDEX IF NOT EXISTS idx_auto_episodes_state ON episodes(state);
        """)
        # A process restart discards the in-memory Telegram queue. Requeue any
        # episode left marked as queued so it can be retried after restart.
        db.execute(
            "UPDATE episodes SET state=CASE WHEN state='queued_update' THEN 'pending_update' ELSE 'pending' END "
            "WHERE state IN ('queued','queued_update')"
        )

def _language_codes(raw: str) -> list[str]:
    if not raw or raw.strip().lower() == "none":
        return []
    result = []
    for token in raw.split(","):
        cleaned = re.sub(r"\s*\([^)]*\)\s*$", "", token.strip()).lstrip("☆* ").strip().lower()
        code = LANGUAGES.get(cleaned)
        if code and code not in result:
            result.append(code)
    return result

def parse_catalogue(service: str, output: str) -> dict[str, Any]:
    """Parse aniDL's human-readable series catalogue into stable episode records."""
    service = service.lower()
    if service not in ("crunchy", "hidive"):
        raise ValueError("service must be 'crunchy' or 'hidive'")

    series_id = None
    series_title = ""
    seasons: list[dict[str, Any]] = []
    current_season = None
    current_episode = None
    flat_numbers: dict[int, list[int]] = {}

    def commit_episode() -> None:
        nonlocal current_episode
        if current_episode is not None and current_season is not None:
            current_season["episodes"].append(current_episode)
        current_episode = None

    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        if service == "crunchy":
            m = CR_SERIES.match(line)
            if m:
                commit_episode()
                series_id, series_title = m.group("id"), m.group("title").strip()
                current_season = None
                continue
            m = CR_SEASON.match(line)
            if m and series_id:
                commit_episode()
                season_title = m.group("title").strip()
                if SPECIAL.search(season_title):
                    current_season = None
                    continue
                current_season = {
                    "season_id": m.group("id"), "season_number": m.group("number"),
                    "episodes": [], "counter": 0,
                }
                seasons.append(current_season)
                continue
            m = CR_EPISODE.match(line)
            if m and series_id and current_season is not None:
                commit_episode()
                if m.group("kind").upper() == "S":
                    continue
                title = m.group("title").strip()
                if title.lower().startswith("pv"):
                    continue
                current_season["counter"] += 1
                parts = title.rsplit(" - ", 1)
                clean_title = parts[-1].strip() if len(parts) > 1 else title
                current_episode = {
                    "episode_number": str(current_season["counter"]),
                    "title": clean_title, "dubs": [],
                }
                continue
        else:
            m = HD_SERIES.match(line)
            if m:
                commit_episode()
                series_id, series_title = m.group("id"), m.group("title").strip()
                current_season = None
                continue
            if HD_SPECIAL_SEASON.match(line):
                commit_episode()
                current_season = None
                continue
            m = HD_SEASON.match(line)
            if m and series_id:
                commit_episode()
                current_season = {
                    "season_id": m.group("id"), "season_number": m.group("number"),
                    "episodes": [], "counter": 0,
                }
                seasons.append(current_season)
                continue
            m = HD_EPISODE.match(line)
            if m and series_id and current_season is not None:
                commit_episode()
                title = m.group("title").strip()
                current_episode = {
                    "provider_episode_id": m.group("id"),
                    "episode_number": "", "title": title, "dubs": [],
                }
                continue
            m = HD_FLAT.match(line)
            if m:
                # Flat download-number rows follow the hierarchical episode tree.
                commit_episode()
                number = m.group("number")
                if "." not in number:
                    flat_numbers.setdefault(int(m.group("season")), []).append(int(number))
                continue

        if current_episode is not None:
            versions = re.match(r"^-\s*Versions:\s*(.+)$", line, re.I)
            if versions:
                current_episode["dubs"] = _language_codes(versions.group(1))
            continue

    commit_episode()
    if not series_id:
        raise RuntimeError("aniDL catalogue output did not contain a recognized series header")

    for season in seasons:
        if service == "hidive":
            numbers = flat_numbers.get(int(season["season_number"]), [])
            kept = []
            for index, episode in enumerate(season["episodes"]):
                title = episode["title"]
                if UNRELEASED.search(title) or SPECIAL.search(title):
                    continue
                download_number = numbers[index] if index < len(numbers) else index + 1
                if download_number <= 0:
                    continue
                episode["episode_number"] = str(download_number)
                kept.append(episode)
            season["episodes"] = kept
        else:
            season["episodes"] = [
                ep for ep in season["episodes"]
                if not UNRELEASED.search(ep["title"]) and not SPECIAL.search(ep["title"])
            ]
        season.pop("counter", None)

    return {"series_id": series_id, "title": series_title, "seasons": seasons}

def fetch_catalogue(service: str, series_id: str) -> dict[str, Any]:
    command = ["./aniDL", "--service", service, "--srz", str(series_id)]
    result = subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=CATALOGUE_TIMEOUT, check=False,
    )
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    if result.returncode != 0:
        tail = output[-1200:]
        raise RuntimeError(f"aniDL catalogue query failed (exit {result.returncode}): {tail}")
    catalogue = parse_catalogue(service, output)
    if str(catalogue["series_id"]).lower() != str(series_id).lower():
        raise RuntimeError("aniDL returned a different series ID than the requested subscription")
    return catalogue

def add_subscription(service: str, catalogue: dict[str, Any], chat_id: int, user_id: int) -> int:
    now = time.time()
    with _connect() as db:
        cur = db.execute(
            "INSERT INTO subscriptions(service,series_id,title,chat_id,user_id,created_at,last_checked) "
            "VALUES(?,?,?,?,?,?,?)",
            (service, catalogue["series_id"], catalogue["title"], chat_id, user_id, now, now),
        )
        sub_id = cur.lastrowid
        for season in catalogue["seasons"]:
            for ep in season["episodes"]:
                # Baseline every known episode, including episodes whose audio
                # metadata is currently empty. Otherwise a later dub/metadata
                # refresh can make an old episode look newly released.
                db.execute(
                    "INSERT OR IGNORE INTO episodes(subscription_id,season_id,season_number,episode_number,title,available_dubs,state,last_checked) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (sub_id, season["season_id"], season["season_number"], ep["episode_number"],
                     ep["title"], json.dumps(sorted(set(ep["dubs"]))), "baseline", now),
                )
        return int(sub_id)

def list_subscriptions(chat_id: int | None = None) -> list[dict[str, Any]]:
    with _connect() as db:
        if chat_id is None:
            rows = db.execute("SELECT * FROM subscriptions ORDER BY id").fetchall()
        else:
            rows = db.execute("SELECT * FROM subscriptions WHERE chat_id=? ORDER BY id", (chat_id,)).fetchall()
        return [dict(row) for row in rows]

def backfill_baseline(sub: dict[str, Any], catalogue: dict[str, Any]) -> int:
    """Baseline the current catalogue for an existing subscription without queuing it.

    Existing downloaded records are preserved. Existing queued/pending records
    represented by the current catalogue are reset to baseline so a parser
    recovery does not trigger a catch-up download of the whole back catalogue.
    """
    if sub["service"] != ("hidive" if sub["service"] == "hidive" else "crunchy"):
        raise ValueError("subscription service is invalid")
    if str(sub["series_id"]).lower() != str(catalogue["series_id"]).lower():
        raise ValueError("catalogue series ID does not match the subscription")

    now = time.time()
    changed = 0
    with _connect() as db:
        for season in catalogue["seasons"]:
            for ep in season["episodes"]:
                values = (
                    sub["id"], str(season["season_id"]), str(season["season_number"]),
                    str(ep["episode_number"]), ep["title"],
                    json.dumps(sorted(set(ep["dubs"]))), now,
                )
                cur = db.execute(
                    "INSERT OR IGNORE INTO episodes(subscription_id,season_id,season_number,episode_number,title,available_dubs,state,last_checked) "
                    "VALUES(?,?,?,?,?,?,'baseline',?)",
                    values,
                )
                changed += cur.rowcount
                db.execute(
                    "UPDATE episodes SET title=?,available_dubs=?,state='baseline',last_checked=? "
                    "WHERE subscription_id=? AND season_id=? AND episode_number=? "
                    "AND state IN ('queued','pending','queued_update','pending_update','baseline')",
                    (ep["title"], json.dumps(sorted(set(ep["dubs"]))), now,
                     sub["id"], str(season["season_id"]), str(ep["episode_number"])),
                )
    return changed

def remove_subscription(sub_id: int, chat_id: int) -> bool:
    with _connect() as db:
        cur = db.execute("DELETE FROM subscriptions WHERE id=? AND chat_id=?", (sub_id, chat_id))
        return cur.rowcount > 0

def apply_catalogue(sub: dict[str, Any], catalogue: dict[str, Any]) -> list[dict[str, Any]]:
    """Persist one scan and return only newly released episodes or missing-dub updates."""
    now = time.time()
    service = sub["service"]
    preferred = {"eng", "hin"} if service == "crunchy" else {"eng"}
    jobs = []
    with _connect() as db:
        db.execute("UPDATE subscriptions SET last_checked=? WHERE id=?", (now, sub["id"]))
        for season in catalogue["seasons"]:
            for ep in season["episodes"]:
                season_id = str(season["season_id"])
                episode_number = str(ep["episode_number"])
                available = sorted(set(ep["dubs"]))
                # An episode without confirmed audio metadata is not yet ready
                # for a download; revisit it on the next provider scan.
                if not available:
                    continue
                row = db.execute(
                    "SELECT * FROM episodes WHERE subscription_id=? AND season_id=? AND episode_number=?",
                    (sub["id"], season_id, episode_number),
                ).fetchone()
                if row is None:
                    db.execute(
                        "INSERT INTO episodes(subscription_id,season_id,season_number,episode_number,title,available_dubs,state,last_checked) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (sub["id"], season_id, str(season["season_number"]), episode_number,
                         ep["title"], json.dumps(available), "queued", now),
                    )
                    jobs.append({
                        "subscription_id": sub["id"], "service": service,
                        "series_id": sub["series_id"], "series_title": sub["title"],
                        "season_id": season_id, "season_number": str(season["season_number"]),
                        "episode_number": episode_number, "episode_title": ep["title"],
                        "available_dubs": available, "kind": "new",
                        "chat_id": sub["chat_id"], "user_id": sub["user_id"],
                    })
                    continue

                downloaded = set(json.loads(row["downloaded_dubs"] or "[]"))
                old_state = row["state"]
                if old_state == "downloaded":
                    newly_available = (set(available) & preferred) - downloaded
                    if newly_available:
                        db.execute(
                            "UPDATE episodes SET available_dubs=?,state='queued_update',last_checked=? "
                            "WHERE subscription_id=? AND season_id=? AND episode_number=?",
                            (json.dumps(available), now, sub["id"], season_id, episode_number),
                        )
                        jobs.append({
                            "subscription_id": sub["id"], "service": service,
                            "series_id": sub["series_id"], "series_title": sub["title"],
                            "season_id": season_id, "season_number": str(season["season_number"]),
                            "episode_number": episode_number, "episode_title": ep["title"],
                            "available_dubs": available, "kind": "dub_update",
                            "chat_id": sub["chat_id"], "user_id": sub["user_id"],
                        })
                    else:
                        db.execute(
                            "UPDATE episodes SET available_dubs=?,last_checked=? "
                            "WHERE subscription_id=? AND season_id=? AND episode_number=?",
                            (json.dumps(available), now, sub["id"], season_id, episode_number),
                        )
                elif old_state in ("pending", "pending_update"):
                    db.execute(
                        "UPDATE episodes SET available_dubs=?,state='queued',last_checked=? "
                        "WHERE subscription_id=? AND season_id=? AND episode_number=?",
                        (json.dumps(available), now, sub["id"], season_id, episode_number),
                    )
                    jobs.append({
                        "subscription_id": sub["id"], "service": service,
                        "series_id": sub["series_id"], "series_title": sub["title"],
                        "season_id": season_id, "season_number": str(season["season_number"]),
                        "episode_number": episode_number, "episode_title": ep["title"],
                        "available_dubs": available, "kind": "retry",
                        "chat_id": sub["chat_id"], "user_id": sub["user_id"],
                    })
                else:
                    db.execute(
                        "UPDATE episodes SET available_dubs=?,last_checked=? "
                        "WHERE subscription_id=? AND season_id=? AND episode_number=?",
                        (json.dumps(available), now, sub["id"], season_id, episode_number),
                    )
    return jobs

def mark_job_result(job: dict[str, Any], success: bool) -> None:
    with _connect() as db:
        if success:
            db.execute(
                "UPDATE episodes SET state='downloaded',downloaded_dubs=available_dubs "
                "WHERE subscription_id=? AND season_id=? AND episode_number=?",
                (job["subscription_id"], job["season_id"], job["episode_number"]),
            )
        else:
            db.execute(
                "UPDATE episodes SET state='pending' "
                "WHERE subscription_id=? AND season_id=? AND episode_number=?",
                (job["subscription_id"], job["season_id"], job["episode_number"]),
            )
