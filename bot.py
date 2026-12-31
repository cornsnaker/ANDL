import os
import json
import subprocess
import time
import logging
import asyncio
import re
import shutil
import anitopy
import requests
from pyrogram import Client, filters
from pyrogram.errors import FloodWait, MessageNotModified, PeerIdInvalid
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from dotenv import load_dotenv, set_key
from typing import Optional, Tuple, Dict, Any
from types import SimpleNamespace
from pymongo import MongoClient
from requests_toolbelt import MultipartEncoder, MultipartEncoderMonitor
import progress_utils

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# Load environment variables from .env file
load_dotenv()

# Import after dotenv so AUTO_* settings are read from .env.
import auto_download

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(BASE_DIR, '.env')
ASSET_UPLOAD_DIRS = {'widevine': 'widevine', 'playready': 'playready'}
ENV_EDITABLE_KEYS = {'ADMIN_IDS','DB_CHANNEL_ID','VIDEO_DIR','LOGS_DIR','CHAPTERS_FILE','VMUX_TIMEOUT','MAX_QUEUE_SIZE','AUTO_DB_PATH','AUTO_CHECK_INTERVAL','AUTO_CATALOGUE_TIMEOUT','GIT_UPDATE_DIR'}
MAX_ASSET_UPLOAD_BYTES = 250 * 1024 * 1024

# Get environment variables
API_ID = int(os.getenv("API_ID"))
API_HASH = os.getenv("API_HASH")
BOT_TOKEN = os.getenv("BOT_TOKEN")
MONGO_URL = os.getenv("MONGO_URL")
VIDEO_DIR = os.getenv("VIDEO_DIR", "./videos")
LOGS_DIR = os.getenv("LOGS_DIR", "./logs")
CHAPTERS_FILE = os.getenv("CHAPTERS_FILE", "./chapters.txt")
OWNER_ID = int(os.getenv("OWNER_ID"))
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()]
DB_CHANNEL_ID_STR = os.getenv("DB_CHANNEL_ID")
DB_CHANNEL_ID = int(DB_CHANNEL_ID_STR) if DB_CHANNEL_ID_STR and DB_CHANNEL_ID_STR.strip().lstrip('-').isdigit() else None
PERMITTED_USERS_FILE = "permitted_users.txt"
# How long (seconds) to wait for the user to send a video file for --vmux
VMUX_TIMEOUT = int(os.getenv("VMUX_TIMEOUT", "900"))
# Maximum number of active + queued download tasks.
MAX_QUEUE_SIZE = max(1, int(os.getenv("MAX_QUEUE_SIZE", "20")))
# Keep Telegram error replies below Telegram's message length limit.
MAX_TELEGRAM_ERROR_CHARS = 3500

# Create the Client
app = Client(
    "anime_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    max_concurrent_transmissions=4
)

# Global variables for queue and task management
download_queue = asyncio.Queue()
active_tasks: Dict[int, Dict[str, Any]] = {}
task_counter = 0
worker_running = False
auto_monitor_task = None
pending_asset_uploads: Dict[Tuple[int, int], str] = {}
auto_download.init_db()

# Simple cache for AniList cover images
anilist_cover_cache = {}

# --- MongoDB Connection ---
if MONGO_URL:
    try:
        mongo_client = MongoClient(MONGO_URL)
        db = mongo_client.get_database("anime_bot_db")
        logs_collection = db.get_collection("download_logs")
        logging.info("Connected to MongoDB successfully.")
    except Exception as e:
        logging.error(f"Failed to connect to MongoDB: {e}")
        mongo_client = None
else:
    mongo_client = None
    logging.warning("MongoDB URL not provided. Logging to database will be disabled.")

def insert_log_to_db(log_data: Dict[str, Any]):
    """Inserts a log entry into the MongoDB database."""
    if mongo_client:
        try:
            logs_collection.insert_one(log_data)
        except Exception as e:
            logging.error(f"Failed to insert log into MongoDB: {e}")

# --- Permission Management ---
def get_permitted_users() -> set:
    """Reads the list of permitted user IDs from a file."""
    try:
        with open(PERMITTED_USERS_FILE, 'r') as f:
            return {int(line.strip()) for line in f if line.strip()}
    except FileNotFoundError:
        return set()

def add_permitted_user(user_id: int):
    """Adds a new user ID to the permitted users list."""
    permitted_users = get_permitted_users()
    if user_id not in permitted_users:
        with open(PERMITTED_USERS_FILE, 'a') as f:
            f.write(f"{user_id}\n")
        return True
    return False

def remove_permitted_user(user_id: int):
    """Removes a user ID from the permitted users list."""
    permitted_users = get_permitted_users()
    if user_id in permitted_users:
        permitted_users.remove(user_id)
        with open(PERMITTED_USERS_FILE, 'w') as f:
            for uid in permitted_users:
                f.write(f"{uid}\n")
        return True
    return False

def is_admin(user_id: int) -> bool:
    """Only owner and configured admins can run server-maintenance actions."""
    return user_id in [OWNER_ID] + ADMIN_IDS


def is_permitted(user_id: int) -> bool:
    """Checks if a user is permitted to use the bot."""
    return is_admin(user_id) or user_id in get_permitted_users()


def can_manage_task(task_info: Dict[str, Any], user_id: int) -> bool:
    """Allow a task owner or bot owner/admin to operate on a task."""
    if not is_permitted(user_id):
        return False
    return task_info.get('user_id') == user_id or user_id in [OWNER_ID] + ADMIN_IDS

# --- Helper Functions ---
async def send_log_message(text: str, file_path: Optional[str] = None, file_id: Optional[str] = None):
    """Sends a log message and an optional file to the database channel."""
    if DB_CHANNEL_ID:
        try:
            if file_id:
                await app.send_document(DB_CHANNEL_ID, document=file_id, caption=text)
            elif file_path and os.path.exists(file_path):
                await app.send_document(DB_CHANNEL_ID, document=file_path, caption=text)
            else:
                await app.send_message(DB_CHANNEL_ID, text)
        except PeerIdInvalid:
            logging.error(f"Failed to send log message: Invalid DB_CHANNEL_ID. Please check the environment variable.")
        except Exception as e:
            logging.error(f"Failed to send log message to DB channel: {e}")

def shorten_anime_name(name: str, max_length: int = 25) -> str:
    """Shortens the anime name if it exceeds the specified maximum length."""
    # First, normalize spaces in the name (replace multiple spaces with single space)
    name = re.sub(r'\s+', ' ', name.strip())
    
    if len(name) <= max_length:
        return name
    
    # Try to split by colon or pipe and use the first part
    parts = re.split(r'[:|]', name)
    shortened_name = parts[0].strip()
    
    # If still too long, truncate intelligently
    if len(shortened_name) > max_length:
        # Try to break at word boundary if possible
        target_length = max_length - 4  # Leave room for " ..."
        truncated = shortened_name[:target_length]
        
        # Find the last space to break at word boundary
        last_space = truncated.rfind(' ')
        if last_space > target_length * 0.7:  # Only use word boundary if it's not too far back
            truncated = truncated[:last_space]
        
        shortened_name = truncated.rstrip() + " ..."
    
    return shortened_name.strip()

def auto_rename_with_anitopy(file_path: str, service: str = "crunchy") -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
    """Renames the file using anitopy and adds service prefix. Returns (new_path, thumbnail, anime_title, display_name)."""
    try:
        filename = os.path.basename(file_path)
        logging.info(f"Processing file: {filename}")
        
        # Parse with anitopy to get metadata
        parsed = anitopy.parse(filename)
        logging.info(f"Anitopy parsed data: {parsed}")
        
        anime_title, season, episode = extract_anime_info(filename)
        if not anime_title:
            logging.warning("Could not extract anime info, using fallback")
            return file_path, None, None, None

        prefix = "[HD]" if service.lower() == "hidive" else "[CR]"
        
        # Extract resolution from anitopy or fallback to regex
        resolution = parsed.get("video_resolution") if parsed else None
        if not resolution:
            resolution_match = re.search(r"\[(\d+p)\]", filename)
            resolution = resolution_match.group(1) if resolution_match else "1080p"
        
        # Shorten the title for display
        shortened_title = shorten_anime_name(anime_title, max_length=25)
        
        # Build SIMPLE disk filename (no special characters, underscores for spaces)
        # Remove all problematic characters including brackets, apostrophes, etc
        safe_title = re.sub(r'[^a-zA-Z0-9\s-]', '', shortened_title)
        safe_title = safe_title.strip().replace(' ', '_')
        safe_title = re.sub(r'_+', '_', safe_title)  # Remove multiple underscores
        service_prefix = "HD" if service.lower() == "hidive" else "CR"
        disk_name = f"{service_prefix}_{safe_title}_S{season}E{episode}_{resolution}.mkv"
        new_file_path = os.path.join(os.path.dirname(file_path), disk_name)
        # Never let a repeated episode download overwrite an earlier local copy.
        if os.path.exists(new_file_path) and os.path.abspath(new_file_path) != os.path.abspath(file_path):
            stem, ext = os.path.splitext(new_file_path)
            new_file_path = f"{stem}_{int(time.time() * 1000)}{ext}"
        
        # Build PRETTY display name for Telegram (with proper formatting)
        # Clean the shortened title for display - remove ONLY truly problematic chars but keep readable ones
        # Keep: letters, numbers, spaces, hyphens, apostrophes, periods, commas
        # Remove: anything that could cause filename corruption on different systems
        display_title = re.sub(r'[^\w\s\-\'.,!?()]', '', shortened_title, flags=re.UNICODE)
        display_title = re.sub(r'\s+', ' ', display_title).strip()  # Normalize spaces
        
        # Extract optional metadata
        release_group = parsed.get("release_group") if parsed else None
        video_term = parsed.get("video_term") if parsed else None
        audio_term = parsed.get("audio_term") if parsed else None
        
        # Build metadata string - ensure all parts are clean
        metadata_parts = []
        if release_group and release_group.upper() not in ["CR", "CRUNCHY", "CRUNCHYROLL", "HD", "HIDIVE"]:
            # Clean release group name
            clean_rg = re.sub(r'[^\w\s-]', '', str(release_group), flags=re.UNICODE).strip()
            if clean_rg:
                metadata_parts.append(clean_rg)
        if video_term:
            clean_vt = re.sub(r'[^\w\s-]', '', str(video_term), flags=re.UNICODE).strip()
            # Skip HD-related and resolution terms (resolution is added separately)
            if clean_vt and clean_vt.upper() not in ["HD", "HIDIVE", "1080P", "720P", "480P", "2160P", "4K"]:
                metadata_parts.append(clean_vt)
        if audio_term:
            clean_at = re.sub(r'[^\w\s-]', '', str(audio_term), flags=re.UNICODE).strip()
            if clean_at:
                metadata_parts.append(clean_at)
        metadata_parts.append(resolution)
        
        metadata_str = ", ".join(metadata_parts)
        
        # Final display name with proper formatting - ASCII-safe
        display_name = f"{prefix} {display_title} - S{season}E{episode} [{metadata_str}].mkv"
        # Ensure the display name is ASCII-encodable to avoid Telegram issues
        display_name = display_name.encode('ascii', 'ignore').decode('ascii')
        logging.info(f"Display name: {display_name}")
        
        # Rename the actual file on disk
        os.rename(file_path, new_file_path)
        logging.info(f"Renamed file to: {disk_name}")

        # Fetch cover art
        cover_url = fetch_anilist_cover(anime_title)
        if not cover_url:
            fallback_title = re.sub(r'[-:]', ' ', anime_title).strip()
            cover_url = fetch_anilist_cover(fallback_title)

        thumbnail_path = None
        if cover_url:
            thumbnail_path = f"{os.path.splitext(new_file_path)[0]}_cover.jpg"
            if not download_cover_image(cover_url, thumbnail_path):
                thumbnail_path = None

        return new_file_path, thumbnail_path, anime_title, display_name
    except Exception as e:
        logging.error(f"Renaming error: {e}", exc_info=True)
        return file_path, None, None, None

def extract_anime_info(filename: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Extracts anime title, season, and episode number."""
    try:
        # Don't replace underscores initially - let anitopy handle the raw filename
        video = anitopy.parse(filename)
        logging.info(f"Anitopy parse result for '{filename}': {video}")
        
        if not video:
            logging.warning(f"Anitopy returned empty result for: {filename}")
            return None, None, None

        anime_title = video.get("anime_title", "Unknown")
        if not anime_title or anime_title == "Unknown":
            logging.warning(f"No anime title found in: {filename}")
            return None, None, None

        # Remove brackets and parentheses with content
        anime_title = re.sub(r'\[.*?\]', '', anime_title).strip()
        anime_title = re.sub(r'\(.*?\)', '', anime_title).strip()

        # Remove leading "CR" or "Crunchyroll" if it was mistakenly parsed as part of the title
        # This often happens if the filename was already renamed to "CR_Title..."
        anime_title = re.sub(r'^(CR|Crunchyroll)[_\s]+', '', anime_title, flags=re.IGNORECASE).strip()

        # Only remove unsafe filename characters, but keep hyphens, apostrophes, and common punctuation
        # Remove: / \ : * ? " < > |
        anime_title = re.sub(r'[/\\:*?"<>|]', '', anime_title).strip()
        # Clean up multiple spaces
        anime_title = re.sub(r'\s+', ' ', anime_title).strip()

        # Extract season number with validation
        season_raw = video.get("anime_season")
        logging.info(f"Raw season value: {season_raw} (type: {type(season_raw)})")
        
        if season_raw:
            try:
                season_num = int(season_raw)
                # Validate season number (should be reasonable, not 52!)
                if season_num < 1 or season_num > 20:
                    logging.warning(f"Suspicious season number {season_num}, defaulting to 01")
                    season = "01"
                else:
                    season = str(season_num).zfill(2)
            except (ValueError, TypeError):
                logging.warning(f"Could not parse season '{season_raw}', defaulting to 01")
                season = "01"
        else:
            season = "01"
        
        # Extract episode number with validation
        episode_raw = video.get("episode_number")
        logging.info(f"Raw episode value: {episode_raw} (type: {type(episode_raw)})")
        
        if episode_raw:
            try:
                # Handle both single episode and list of episodes
                if isinstance(episode_raw, list):
                    episode_num = int(episode_raw[0])
                else:
                    episode_num = int(episode_raw)
                episode = str(episode_num).zfill(2)
            except (ValueError, TypeError):
                logging.warning(f"Could not parse episode '{episode_raw}', defaulting to 01")
                episode = "01"
        else:
            episode = "01"
        
        logging.info(f"Extracted: title='{anime_title}', season={season}, episode={episode}")
        return anime_title, season, episode
        
    except Exception as e:
        logging.error(f"Error extracting anime info: {e}", exc_info=True)
        return None, None, None

def fetch_anilist_cover(anime_title: str, retries: int = 3) -> Optional[str]:
    """Fetches the cover image URL from AniList with caching."""
    if anime_title in anilist_cover_cache:
        return anilist_cover_cache[anime_title]

    query = '''
    query ($search: String) {
        Media (search: $search, type: ANIME) {
            title { romaji english }
            coverImage { large }
        }
    }
    '''
    variables = {'search': anime_title}
    for _ in range(retries):
        try:
            response = requests.post('https://graphql.anilist.co', 
                                     json={'query': query, 'variables': variables}, timeout=(5, 20))
            if response.status_code == 200:
                data = response.json()
                cover_url = data.get('data', {}).get('Media', {}).get('coverImage', {}).get('large')
                if cover_url:
                    anilist_cover_cache[anime_title] = cover_url
                return cover_url
        except requests.exceptions.RequestException as e:
            logging.error(f"AniList API Error (retrying): {e}")
            time.sleep(2)
    return None

def download_cover_image(url: str, save_path: str) -> bool:
    """Downloads the cover image from the given URL."""
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        with open(save_path, 'wb') as f:
            f.write(response.content)
        return True
    except requests.exceptions.RequestException as e:
        logging.error(f"Error downloading cover image: {e}")
    except Exception as e:
        logging.error(f"Error writing cover image to file: {e}")
    return False

# --- Subtitle Extraction and Muxing ---
def probe_audio_tracks(input_file):
    """Probes the input file for audio tracks using ffprobe. Returns a list of dicts."""
    try:
        command = [
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_streams", "-select_streams", "a", input_file
        ]
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)
        if result.returncode != 0:
            logging.error(f"ffprobe failed: {result.stderr.decode(errors='replace')}")
            return []

        data = json.loads(result.stdout.decode(errors='replace'))
        tracks = []
        for stream in data.get("streams", []):
            index = stream.get("index", 0)
            tags = stream.get("tags", {})
            language = tags.get("language", "und")
            title = tags.get("title", "")
            codec = stream.get("codec_name", "unknown")
            tracks.append({
                "index": index,
                "language": language,
                "title": title,
                "codec": codec
            })
        return tracks
    except Exception as e:
        logging.error(f"Error probing audio tracks: {e}")
        return []


def smart_mux_audio(target_file, source_file, selected_tracks):
    """
    Muxes selected audio tracks from source_file into target_file.
    - Probes target for existing audio tracks.
    - If a selected source track is EAC3 and target has the same language audio,
      the old track is REPLACED. Otherwise the new track is ADDED alongside.
    - Video and subtitles are always kept from the target.
    """
    try:
        # Probe target audio to know what's already there
        target_audio = probe_audio_tracks(target_file)
        logging.info(f"Target audio tracks: {target_audio}")
        logging.info(f"Selected source tracks to mux: {selected_tracks}")

        # Determine which target audio tracks to remove (replaced by EAC3 from source)
        target_indices_to_remove = set()
        for sel in selected_tracks:
            sel_lang = sel['language']
            sel_codec = sel.get('codec', '').lower()
            if sel_codec in ('eac3', 'ec-3', 'e-ac-3'):
                for t in target_audio:
                    if t['language'] == sel_lang:
                        target_indices_to_remove.add(t['index'])
                        logging.info(
                            f"Will replace target track {t['index']} ({t['language']}/{t.get('codec','')}) "
                            f"with EAC3 from source track {sel['index']}"
                        )

        temp_output = f"{target_file}.smux.mkv"
        command = [
            "ffmpeg", "-y",
            "-fflags", "+genpts",           # Regenerate presentation timestamps
            "-i", target_file,
            "-i", source_file
        ]

        # Map ALL video streams from target (main video + cover arts)
        command.extend(["-map", "0:v?"])

        # Map audio from target (keep tracks NOT being replaced)
        kept_target_audio = []
        for t in target_audio:
            if t['index'] not in target_indices_to_remove:
                command.extend(["-map", f"0:{t['index']}"])
                kept_target_audio.append(t)

        # Map selected audio tracks from source
        for sel in selected_tracks:
            command.extend(["-map", f"1:{sel['index']}"])

        # Map subtitles from target
        command.extend(["-map", "0:s?"])

        # Map attachments (fonts, pictures, etc.) from target
        command.extend(["-map", "0:t?"])

        # Copy everything without re-encoding
        command.extend(["-c", "copy"])

        # Fix audio sync issues when muxing tracks from different source files
        command.extend([
            "-avoid_negative_ts", "make_zero",   # Fix negative timestamp offsets
            "-max_interleave_delta", "0",         # Prevent dropping out-of-sync packets
        ])

        # Set language/title metadata on the newly added audio streams
        # Audio streams in output: kept_target_audio first, then selected_tracks
        audio_out_idx = len(kept_target_audio)
        for sel in selected_tracks:
            lang = sel.get('language', 'und')
            title = sel.get('title', '')
            command.extend([f"-metadata:s:a:{audio_out_idx}", f"language={lang}"])
            if title:
                command.extend([f"-metadata:s:a:{audio_out_idx}", f"title={title}"])
            audio_out_idx += 1

        command.append(temp_output)

        logging.info(f"Running smart smux: {' '.join(command)}")
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)
        if result.returncode != 0:
            logging.error(f"FFmpeg smart smux failed: {result.stderr.decode(errors='replace')}")
            if os.path.exists(temp_output):
                os.remove(temp_output)
            return False

        logging.debug(f"FFmpeg smux stderr: {result.stderr.decode(errors='replace')}")
        os.replace(temp_output, target_file)
        logging.info(f"Successfully smart-muxed audio into: {target_file}")
        return True
    except Exception as e:
        logging.error(f"Error in smart_mux_audio: {e}")
        return False


def probe_video_streams(input_file):
    """Returns the real video streams in a file (cover art / attached pictures are skipped)."""
    try:
        command = [
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_streams", "-select_streams", "v", input_file
        ]
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)
        if result.returncode != 0:
            logging.error(f"ffprobe failed: {result.stderr.decode(errors='replace')}")
            return []
        data = json.loads(result.stdout.decode(errors='replace'))
        streams = []
        for stream in data.get("streams", []):
            if stream.get("disposition", {}).get("attached_pic") == 1:
                continue
            streams.append({
                "index": stream.get("index", 0),
                "codec": stream.get("codec_name", "unknown"),
                "width": stream.get("width"),
                "height": stream.get("height"),
            })
        return streams
    except Exception as e:
        logging.error(f"Error probing video streams: {e}")
        return []


def probe_duration(input_file) -> Optional[float]:
    """Returns the container duration in seconds, or None if it can't be read."""
    try:
        command = [
            "ffprobe", "-v", "quiet", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", input_file
        ]
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)
        return float(result.stdout.decode().strip())
    except (ValueError, TypeError):
        return None
    except Exception as e:
        logging.error(f"Error probing duration: {e}")
        return None


def mux_replace_video(target_file, video_source_file) -> Tuple[bool, str]:
    """
    Replaces the video in target_file with the video track(s) from video_source_file.
    - Video comes from the source file (its audio, subtitles, chapters and attachments are ignored).
    - Audio, subtitles, chapters, attachments (fonts, cover) and tags are kept from the target.
    - If the target has no video (downloaded with --novids), the video is simply added.
    Uses mkvmerge so MKV fonts/attachments and track names survive unchanged.
    Returns (success, message).
    """
    temp_output = f"{target_file}.vmux.mkv"
    try:
        command = [
            "mkvmerge", "-o", temp_output,
            # Input 1: user's video file -> video only
            "--no-audio", "--no-subtitles", "--no-attachments",
            "--no-chapters", "--no-global-tags", "--no-buttons",
            video_source_file,
            # Input 2: downloaded file -> everything except video
            "--no-video",
            target_file,
        ]
        logging.info(f"Running video mux: {' '.join(command)}")
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)
        # mkvmerge: 0 = OK, 1 = OK with warnings, 2 = error
        if result.returncode not in (0, 1) or not os.path.exists(temp_output):
            output = (result.stdout + result.stderr).decode(errors='replace')
            logging.error(f"mkvmerge video mux failed:\n{output}")
            if os.path.exists(temp_output):
                os.remove(temp_output)
            last_line = output.strip().splitlines()[-1] if output.strip() else "unknown error"
            return False, last_line
        if result.returncode == 1:
            logging.warning(f"mkvmerge video mux warnings:\n{result.stdout.decode(errors='replace')}")
        os.replace(temp_output, target_file)
        logging.info(f"Successfully muxed video into: {target_file}")
        return True, "ok"
    except Exception as e:
        logging.error(f"Error in mux_replace_video: {e}")
        if os.path.exists(temp_output):
            os.remove(temp_output)
        return False, str(e)


def build_track_selection_ui(audio_tracks, selected_indices, task_id):
    """Builds the inline keyboard and text for multi-select audio track selection."""
    text = "🎧 **Select audio tracks to mux in:**\n"
    text += "_(tap to toggle, then press Done)_\n\n"
    buttons = []
    for i, track in enumerate(audio_tracks):
        lang = track['language'].upper()
        title = track['title'] or track['codec']
        codec = track.get('codec', '').upper()
        is_selected = track['index'] in selected_indices
        prefix = "✅" if is_selected else "⬜"
        text += f"{prefix} Track {i+1}: **{lang}** — {title} ({codec})\n"
        buttons.append(
            InlineKeyboardButton(
                f"{prefix} {lang} - {title}",
                callback_data=f"smxt_{task_id}_{track['index']}"
            )
        )
    keyboard_rows = [buttons[j:j+2] for j in range(0, len(buttons), 2)]
    keyboard_rows.append([InlineKeyboardButton("✅ Done — Proceed", callback_data=f"smxd_{task_id}")])
    keyboard = InlineKeyboardMarkup(keyboard_rows)
    return text, keyboard


def extract_sign_subtitles(input_file, output_sub_file, use_ontop=False):
    """Extracts sign subtitles marked with specific keywords from the .ass subtitle file.
    
    Args:
        input_file: Path to the video file to extract subtitles from.
        output_sub_file: Path to write filtered sign subtitles.
        use_ontop: If True, include "On Top" in style keywords for matching.
                   Auto-disabled if actor_keyword "Sign" is found in subtitle names
                   (those titles use actor-based detection, not style-based).
    """
    try:
        extract_command = [
            "ffmpeg", "-y", "-i", input_file, "-map", "0:s:0", "-c:s", "ass", output_sub_file
        ]
        result = subprocess.run(extract_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)
        
        if result.returncode != 0:
            logging.error(f"FFmpeg extraction failed for {input_file}: {result.stderr.decode()}")
            return False

        with open(output_sub_file, "r", encoding="utf-8") as f:
            lines = f.readlines()

        # Auto-detect: if any dialogue line has actor_keyword "Sign" in the Name field,
        # it means this title uses actor-based sign detection → disable "On Top" automatically
        actor_keyword = "Sign"
        has_sign_actor = False
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("Dialogue:"):
                parts = stripped.split(",", 9)
                if len(parts) >= 10:
                    name = parts[4].strip()
                    if actor_keyword in name:
                        has_sign_actor = True
                        break

        # Build style_keywords list — "On Top" only included if explicitly requested AND
        # the subtitle doesn't already use actor-based sign detection
        style_keywords = ["BW Phone Bubble", "Text Date"]
        if use_ontop and not has_sign_actor:
            style_keywords.append("On Top")
            logging.info("'On Top' style keyword ENABLED by --ontop flag")
        elif use_ontop and has_sign_actor:
            logging.info("'On Top' style keyword AUTO-DISABLED: actor 'Sign' found in subtitle names")
        else:
            logging.info("'On Top' style keyword OFF (default)")

        in_events = False
        header = []
        sign_lines = []
        effect_text_keywords = ["\\an", "\\fad", "\\pos", "\\fs"]

        for line in lines:
            line = line.strip()
            if line.startswith("[Events]"):
                in_events = True
                header.append(line)
                header.append("Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text")
                continue
            
            if in_events and line.startswith("Dialogue:"):
                parts = line.split(",", 9)
                if len(parts) < 10:
                    continue
                    
                style = parts[3].strip()
                name = parts[4].strip()
                effect = parts[8].strip()
                text = parts[9].strip()
                
                if any(keyword in style for keyword in style_keywords) or \
                   any(keyword in effect or keyword in text for keyword in effect_text_keywords) or \
                   actor_keyword in name:
                    sign_lines.append(line)
                    logging.debug(f"Filtered sign subtitle: {line}")
            elif line.startswith("["):
                in_events = False
                header.append(line)
            elif not in_events:
                header.append(line)

        with open(output_sub_file, "w", encoding="utf-8") as f:
            f.write("\n".join(header))
            if sign_lines:
                f.write("\n" + "\n".join(sign_lines))

        logging.info(f"Sign subtitles extracted to: {output_sub_file}")
        return True
    except Exception as e:
        logging.error(f"Error extracting sign subtitles: {str(e)}")
        return False

def add_sign_subtitles(input_file, sign_sub_file):
    """Adds sign subtitles as the first subtitle track."""
    try:
        temp_output = f"{input_file}.temp.mkv"
        if not os.path.exists(sign_sub_file):
            logging.error(f"Sign subtitle file not found: {sign_sub_file}")
            return False

        command = [
            "mkvmerge", "-o", temp_output,
            input_file,
            "--language", "0:eng", "--track-name", "0:English Sign", "--default-track", "0:yes", sign_sub_file
        ]
        logging.info(f"Running mkvmerge command: {' '.join(command)}")
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)

        if result.returncode != 0:
            logging.error(f"mkvmerge failed:\n{result.stderr.decode()}")
            if os.path.exists(temp_output):
                os.remove(temp_output)
            return False

        os.replace(temp_output, input_file)
        logging.info(f"Successfully added sign subtitles to: {input_file}")
        return True
    except Exception as e:
        logging.error(f"Error in add_sign_subtitles(): {str(e)}")
        temp_output = f"{input_file}.temp.mkv"
        if os.path.exists(temp_output):
            os.remove(temp_output)
        return False

def mux_with_chapters(input_file, chapters_file):
    """Mux the file with chapters."""
    output_file = f"{os.path.splitext(input_file)[0]}_muxed.mkv"
    command = ["mkvmerge", "-o", output_file, input_file, "--chapters", chapters_file]
    result = subprocess.run(command, capture_output=True, text=True, timeout=1800)
    return result, output_file

async def progress(current: int, total: int, message, filename: str, start_time: float, task_id: int):
    """Progress callback for file upload, with cancellation check and enhanced UI."""
    last_update_time_for_message = getattr(message, 'last_update_time', 0)
    current_time = time.time()
    
    if active_tasks.get(task_id, {}).get('status') == 'cancelled':
        raise asyncio.CancelledError("Task was cancelled during upload.")

    if current_time - last_update_time_for_message >= 2 or current == total:
        try:
            elapsed_time = current_time - start_time
            speed = current / elapsed_time if elapsed_time > 0 else 0
            eta = (total - current) / speed if speed > 0 else 0
            progress_percentage = (current / total) * 100
            
            # Format sizes
            current_mb = current / (1024 ** 2)
            total_mb = total / (1024 ** 2)
            speed_mb = speed / (1024 ** 2)

            # Anime styled progress bar
            spinner_idx = int(time.time() / 0.12) % len(progress_utils.SPINNER_FRAMES)
            spinner_frame = progress_utils.SPINNER_FRAMES[spinner_idx]
            progress_bar = progress_utils.render_anime_bar(progress_percentage, width=15, spinner_frame=spinner_frame)

            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel Upload", callback_data=f"cancel_{task_id}")]])

            # Styled text
            header = f"📤 {progress_utils.to_bold_math('Uploading to Telegram...')}"
            file_line = f"📂 {progress_utils.to_fancy('File:')} `{filename}`"
            
            pct_str = f"{progress_percentage:.2f}%"
            progress_line = f"📊 {progress_utils.to_fancy('Progress:')} {progress_utils.to_bold_math(pct_str)}"
            
            size_str = f"{current_mb:.2f} MB / {total_mb:.2f} MB"
            size_line = f"� {progress_utils.to_fancy('Size:')} {size_str}"
            
            speed_str = f"{speed_mb:.2f} MB/s"
            speed_line = f"🚀 {progress_utils.to_fancy('Speed:')} {speed_str}"
            
            eta_str = progress_utils.human_time(eta)
            eta_line = f"⏳ {progress_utils.to_fancy('ETA:')} {eta_str}"
            
            elapsed_str = progress_utils.human_time(elapsed_time)
            elapsed_line = f"⏱ {progress_utils.to_fancy('Elapsed:')} {elapsed_str}"

            await message.edit_text(
                f"{header}\n"
                f"{file_line}\n"
                f"{progress_line}\n"
                f"{progress_bar}\n"
                f"{size_line}\n"
                f"{speed_line}\n"
                f"{eta_line}\n"
                f"{elapsed_line}",
                reply_markup=keyboard
            )
            setattr(message, 'last_update_time', current_time)
        except MessageNotModified:
            pass

async def safe_edit_message(message, text: str, reply_markup: Optional[InlineKeyboardMarkup] = None):
    """Safely edit a message with retry logic."""
    try:
        if message.text == text:
            return
        await message.edit_text(text, reply_markup=reply_markup)
    except FloodWait as e:
        logging.warning(f"Flood wait: Sleeping for {e.x} seconds.")
        await asyncio.sleep(e.x)
        await message.edit_text(text, reply_markup=reply_markup)
    except Exception as e:
        logging.error(f"Failed to edit message: {e}")

async def monitor_log_file(log_file_path: str, status_message, task_id: int):
    """Monitors the log file for cooler progress updates with a cancel button."""
    last_update_time_monitor = time.time()
    progress_bar_length = 12
    
    download_info = {
        'anime_title': 'Unknown',
        'episode_title': 'Unknown',
        'languages': 'Unknown',
        'total_parts': None,
        'crunchy_filename': None,
        'season_number': None,
        'episode_number': None
    }
    
    # Wait for file to exist
    while not os.path.exists(log_file_path):
        await asyncio.sleep(1)
        if active_tasks.get(task_id, {}).get('status') == 'cancelled':
            return

    with open(log_file_path, "r", encoding="utf-8") as f:
        f.seek(0, 0) # Read from the beginning to catch early logs like "Requesting:"
        while True:
            line = f.readline()
            if not line:
                await asyncio.sleep(1)
                continue
            
            if active_tasks.get(task_id, {}).get('status') == 'cancelled':
                return
            
            # --- Crunchyroll specific filename from log for progress messages ---
            # Example: [S1E8] - The Assassin Is Spellbound [✓ English, ✓ Japanese]
            # Example: [S1E19] - Seeing Things
            crunchy_filename_match = re.search(r"^\[(S(\d+)E(\d+))\] - (.+?)(?: \[(✓.+)\])?$", line)
            if crunchy_filename_match:
                episode_code = crunchy_filename_match.group(1) # S1E8
                season_num = crunchy_filename_match.group(2) # 1
                episode_num = crunchy_filename_match.group(3) # 8
                episode_title_text = crunchy_filename_match.group(4) # The Assassin Is Spellbound
                langs_text = crunchy_filename_match.group(5) # ✓ English, ✓ Japanese (Optional)
                
                download_info['crunchy_filename'] = crunchy_filename_match.group(0).strip()
                
                # Update info from this more accurate line
                # Only set Season/Episode if NOT already set (prioritize Requesting line)
                if download_info['season_number'] is None:
                    download_info['season_number'] = season_num
                if download_info['episode_number'] is None:
                    download_info['episode_number'] = episode_num
                
                download_info['episode_title'] = episode_title_text
                download_info['has_crunchy_info'] = True
                
                # Clean languages
                if langs_text:
                    clean_langs = langs_text.replace("✓ ", "").replace(", ", ", ")
                    download_info['languages'] = clean_langs
                
                logging.info(f"Captured Crunchyroll filename info: {download_info['crunchy_filename']}")

            # --- Capture Anime Title from [Z:ID] line if available ---
            # Example: [Z:G0XHWM1JP] The World's Finest Assassin...
            z_match = re.search(r"\[Z:[A-Z0-9]+\]\s*(.+)", line)
            if z_match:
                potential_title = z_match.group(1).strip()
                if potential_title:
                    download_info['anime_title'] = potential_title
                    logging.info(f"Captured Anime Title from Z-ID line: {potential_title}")

            # --- Log Parsing for Progress UI ---
            
            # 1. Capture Title and Episode from "Requesting:" line
            # Example: Requesting: [GE00362157JAJP] Season 1 - 8 - The Assassin Is Spellbound
            # Example: Requesting: Anime Title - 01
            req_match = re.search(r"Requesting:\s*(?:\[.+?\]\s*)?(.+?)\s*-\s*(\d+)(?:\s*-\s*(.+))?", line)
            if req_match:
                title_raw = req_match.group(1).strip()
                ep_num = req_match.group(2).strip()
                episode_name_raw = req_match.group(3).strip() if req_match.group(3) else None
                
                # Remove [ID] prefix if present (e.g. [GR0V2EV57])
                # STRICTLY require brackets to avoid stripping first letter of valid titles (e.g. "Season 2" -> "eason 2")
                title_clean = re.sub(r"^\[[A-Z0-9]+\]\s*", "", title_raw)
                
                # Check if title is actually "Season X"
                season_match = re.match(r"^Season (\d+)$", title_clean, re.IGNORECASE)
                if season_match:
                    download_info['season_number'] = season_match.group(1)
                else:
                    download_info['anime_title'] = title_clean
                
                # Always capture episode number from Requesting (Prioritize User Intent)
                download_info['episode_number'] = ep_num

                # Update Episode Title only if we don't have the better Crunchyroll info
                if not download_info.get('has_crunchy_info'):
                    if episode_name_raw:
                        download_info['episode_title'] = episode_name_raw
                    else:
                        download_info['episode_title'] = f"Episode {ep_num}"
                
            # 2. Capture Audio Languages
            # Example: [INFO] Selected (Available) Audio Languages: eng, jpn
            # Avoid matching "Audio: 137kB/s"
            lang_match = re.search(r"(?:Audio Languages|Audio|Languages):\s*(.+)", line, re.IGNORECASE)
            if lang_match and not download_info.get('has_crunchy_info'):
                captured_lang = lang_match.group(1).strip()
                # Only accept if it doesn't look like a bitrate (no digits followed by kB/s, MB/s, etc.)
                if not re.search(r"\d+\s*[kKmMgG]?[bB]/s", captured_lang):
                    download_info['languages'] = captured_lang

            # 3. Fallback for Title if "Requesting" line missed or different format
            if download_info['anime_title'] == 'Unknown' and not download_info.get('has_crunchy_info'):
                 title_match = re.search(r"\[INFO\] (.+?)(?: \d+ \[S\d+E\d+\]| S\d+ - (\d+))", line)
                 if title_match:
                    title_raw = title_match.group(1).strip()
                    # STRICTLY require brackets here too
                    title_clean = re.sub(r"^\[[A-Z0-9]+\]\s*", "", title_raw)
                    if not re.match(r"^Season \d+$", title_clean, re.IGNORECASE):
                        download_info['anime_title'] = title_clean
                    if title_match.group(2):
                        download_info['episode_number'] = title_match.group(2)
            
            progress_match = re.search(r"(\d+) of (\d+) parts downloaded", line)
            if progress_match:
                current_parts = int(progress_match.group(1))
                total_parts = int(progress_match.group(2))
                
                percentage = int((current_parts / total_parts) * 100) if total_parts > 0 else 0

                # Anime styled progress bar
                spinner_idx = int(time.time() / 0.12) % len(progress_utils.SPINNER_FRAMES)
                spinner_frame = progress_utils.SPINNER_FRAMES[spinner_idx]
                progress_bar = progress_utils.render_anime_bar(percentage, width=15, spinner_frame=spinner_frame)
                
                keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel Download", callback_data=f"cancel_{task_id}")]])

                if time.time() - last_update_time_monitor >= 2 or percentage == 100:
                    try:
                        # Construct Episode Display
                        ep_display = ""
                        if download_info.get('season_number') and download_info.get('episode_number'):
                            ep_display = f"S{download_info['season_number']}E{download_info['episode_number']}"
                        elif download_info.get('episode_number'):
                             ep_display = f"Episode {download_info['episode_number']}"
                        
                        if download_info.get('episode_title') and download_info['episode_title'] != f"Episode {download_info.get('episode_number')}":
                             if ep_display:
                                 ep_display += f" - {download_info['episode_title']}"
                             else:
                                 ep_display = download_info['episode_title']
                        
                        if not ep_display:
                            ep_display = "Unknown Episode"

                        # Styled text
                        header = f"📥 {progress_utils.to_bold_math('Downloading…')}"
                        title_line = f"🎬 {progress_utils.to_fancy(download_info['anime_title'])}"
                        episode_line = f"📺 {progress_utils.to_fancy(ep_display)}"
                        audio_line = f"🔊 {progress_utils.to_fancy('Audio:')} {download_info['languages']}"
                        
                        pct_str = f"{percentage}%"
                        progress_line = f"❄️ {progress_utils.to_fancy('Progress:')} {progress_utils.to_bold_math(pct_str)}"
                        
                        parts_str = f"{current_parts} / {total_parts}"
                        parts_line = f"📦 {progress_utils.to_fancy('Parts:')} {progress_utils.to_bold_math(parts_str)}"

                        await status_message.edit_text(
                            f"{header}\n"
                            f"{title_line}\n"
                            f"{episode_line}\n"
                            f"{audio_line}\n\n"
                            f"{progress_line}\n"
                            f"{progress_bar}\n\n"
                            f"{parts_line}",
                            reply_markup=keyboard
                        )
                        last_update_time_monitor = time.time()
                    except MessageNotModified:
                        pass
            elif "Decrypted and Muxed" in line:
                # Capture the final filename from the log, which is different
                file_name_from_log_match = re.search(r"Decrypted and Muxed: (.+)", line)
                if file_name_from_log_match:
                    active_tasks[task_id]['final_filename_from_log'] = file_name_from_log_match.group(1).strip()
                    logging.info(f"Captured final filename from log for renaming: {active_tasks[task_id]['final_filename_from_log']}")

                await safe_edit_message(status_message, "✅ Download complete! Processing...", reply_markup=None)
                return

async def update_gofile_progress(message, current, total, start_time, task_id):
    """Updates the progress message for GoFile uploads."""
    await progress(current, total, message, "GoFile Upload", start_time, task_id)



def upload_to_gofile_sync(file_path, message, task_id, loop):
    """Synchronous function to upload to GoFile with progress using requests_toolbelt."""
    try:
        upload_url = "https://store1.gofile.io/uploadFile"
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'}
        
        file_name = os.path.basename(file_path)
        file_size = os.path.getsize(file_path)
        start_time = time.time()
        last_update_time = [0]  # List to allow modification in inner function

        def callback(monitor):
            if active_tasks.get(task_id, {}).get('status') == 'cancelled':
                raise Exception("Cancelled")
            
            current_time = time.time()
            if current_time - last_update_time[0] >= 2 or monitor.bytes_read == monitor.len:
                last_update_time[0] = current_time
                asyncio.run_coroutine_threadsafe(
                    update_gofile_progress(message, monitor.bytes_read, monitor.len, start_time, task_id),
                    loop
                )

        with open(file_path, 'rb') as upload_file:
            encoder = MultipartEncoder(
                fields={'file': (file_name, upload_file, 'application/octet-stream')}
            )
            monitor = MultipartEncoderMonitor(encoder, callback)
            headers['Content-Type'] = monitor.content_type
            response = requests.post(upload_url, data=monitor, headers=headers, timeout=(15, 300))
            
        if response.status_code != 200:
             raise Exception(f"GoFile upload HTTP {response.status_code}: {response.text}")

        try:
            data = response.json()
        except ValueError:
             raise Exception(f"GoFile upload JSONDecodeError. Body: {response.text}")

        if data.get("status") == "ok":
            return data["data"]["downloadPage"]
        else:
            raise Exception(f"GoFile upload failed: {data}")

    except Exception as e:
        logging.error(f"GoFile upload error: {e}")
        raise e

async def process_download_task(client, message, anime_id: str, other_options: str, task_id: int):
    """Handles the entire lifecycle of a single download and upload task, with secure command building."""
    
    cmd_name = message.command[0].lower()
    is_sign_command = cmd_name.endswith('sign') or cmd_name == 'smux'
    is_smux_command = cmd_name in ('smux', 'animux')
    
    # Detect and strip --ontop BEFORE building the aniDL command
    # Check both anime_id and other_options since user can put it anywhere
    combined_check = f"{anime_id} {other_options}".lower()
    use_ontop = '--ontop' in combined_check
    if use_ontop:
        anime_id = re.sub(r'--ontop', '', anime_id, flags=re.IGNORECASE).strip()
        anime_id = re.sub(r'\s+', ' ', anime_id)
        other_options = re.sub(r'--ontop', '', other_options, flags=re.IGNORECASE).strip()
        other_options = re.sub(r'\s+', ' ', other_options)

    # Detect and strip --vmux (bot-only flag: ask for a video file after download)
    combined_check = f"{anime_id} {other_options}".lower()
    use_vmux = '--vmux' in combined_check
    if use_vmux:
        anime_id = re.sub(r'\s+', ' ', re.sub(r'--vmux', '', anime_id, flags=re.IGNORECASE)).strip()
        other_options = re.sub(r'\s+', ' ', re.sub(r'--vmux', '', other_options, flags=re.IGNORECASE)).strip()

    # If the ID slot only held a bot flag (e.g. "/anidl --vmux GRDQNQ9VR"), take the next token as the ID
    if not anime_id and other_options:
        anime_id, _, other_options = other_options.partition(' ')
    
    full_args_str = f"{anime_id} {other_options}".strip()
    
    auto_job = active_tasks.get(task_id, {}).get('auto_job')

    # Automatic jobs already carry provider series, season and episode IDs.
    if auto_job:
        service = auto_job["service"]
        command = [
            "./aniDL", "--service", service, "--srz", anime_id,
            "-s", auto_job["season_id"], "-e", auto_job["episode_number"],
        ]
        command.extend(other_options.split())
    # Check if the user is providing CLI-style arguments (starts with -)
    elif anime_id.startswith("-"):
        # Raw arguments mode: Trust the user's command construction
        service = "hidive" if "hidive" in full_args_str.lower() else "crunchy"
        command = ["./aniDL"] + full_args_str.split()
    else:
        # Standard mode: [ID] [OPTIONS]
        service = "hidive" if "--hidive" in other_options.lower() else "crunchy"

        # Base command list
        command = ["./aniDL", "--service", service]

        # Add anime ID based on service
        if service == "hidive":
            command.extend(["-s", anime_id])
        else:
            command.extend(["--srz", anime_id])

        # Safely split and add other options, avoiding shell=True
        try:
            command.extend(other_options.split())
        except Exception as e:
            logging.error(f"Error parsing options for task {task_id}: {e}")
            await message.reply_text(f"❌ Error parsing options. Please check your command format.")
            return

    # Each queue item owns only files created during its own download.
    os.makedirs(VIDEO_DIR, exist_ok=True)
    os.makedirs(LOGS_DIR, exist_ok=True)
    preexisting_video_files = {}
    for name in os.listdir(VIDEO_DIR):
        path = os.path.join(VIDEO_DIR, name)
        if os.path.isfile(path):
            stat = os.stat(path)
            preexisting_video_files[name] = (stat.st_mtime_ns, stat.st_size)
    active_tasks[task_id]['owned_files'] = []
    active_tasks[task_id]['upload_success'] = False

    # The worker is serial, so this task exclusively owns latest.log.
    log_file_path = os.path.join(LOGS_DIR, "latest.log")
    
    status_message = await message.reply_text(f"⚙️ Starting download for task `{task_id}`...")
    active_tasks[task_id]['status_message'] = status_message
    active_tasks[task_id]['status'] = 'downloading'

    try:
        if not os.path.isfile("./aniDL"):
            await safe_edit_message(status_message, "❌ Error: aniDL tool not found.")
            return
            
        # Open in write mode to overwrite previous logs
        with open(log_file_path, "w", encoding="utf-8") as log_file:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=log_file,
                stderr=log_file
            )
            active_tasks[task_id]['process'] = process
            
            # Monitor the same file we are writing to
            log_monitor_task = asyncio.create_task(monitor_log_file(log_file_path, status_message, task_id))
            
            await process.wait()
            log_monitor_task.cancel()
            
        if process.returncode == 0:
            active_tasks[task_id]['status'] = 'renaming'
            created_video_files = [
                os.path.join(VIDEO_DIR, name)
                for name in os.listdir(VIDEO_DIR)
                if os.path.isfile(os.path.join(VIDEO_DIR, name))
                and (
                    name not in preexisting_video_files
                    or (
                        os.stat(os.path.join(VIDEO_DIR, name)).st_mtime_ns,
                        os.stat(os.path.join(VIDEO_DIR, name)).st_size,
                    ) != preexisting_video_files[name]
                )
            ]
            active_tasks[task_id]['owned_files'].extend(created_video_files)
            new_mkv_files = [p for p in created_video_files if p.lower().endswith(".mkv")]
            latest_file = max(new_mkv_files, key=os.path.getmtime) if new_mkv_files else None
            
            if latest_file:
                # Use filename from log if available, otherwise fallback to anitopy
                final_filename = active_tasks[task_id].get('final_filename_from_log')
                
                if final_filename:
                    # The log filename is the base for display name, but we need to clean it
                    # Clean for display - keep readable characters, remove problematic Unicode
                    display_name = re.sub(r'[^\w\s\-\'.,!?()\[\]]', '', final_filename, flags=re.UNICODE)
                    display_name = re.sub(r'\s+', ' ', display_name).strip()
                    # Ensure ASCII-safe to avoid Telegram corruption
                    display_name = display_name.encode('ascii', 'ignore').decode('ascii')
                    
                    # Create a safe disk filename
                    anime_title, season, episode = extract_anime_info(final_filename)
                    if anime_title:
                        # Create safe filename for disk
                        safe_title = re.sub(r'[^a-zA-Z0-9\s-]', '', anime_title)
                        safe_title = safe_title.strip().replace(' ', '_')
                        safe_title = re.sub(r'_+', '_', safe_title)
                        
                        # Extract resolution
                        resolution_match = re.search(r'\[(\d+p)\]', final_filename)
                        resolution = resolution_match.group(1) if resolution_match else "1080p"
                        
                        service_prefix = "HD" if service.lower() == "hidive" else "CR"
                        disk_filename = f"{service_prefix}_{safe_title}_S{season}E{episode}_{resolution}.mkv"
                        final_filepath = os.path.join(VIDEO_DIR, disk_filename)

                        # Construct PRETTY display name (Fixing the issue where display name was just cleaned filename)
                        prefix = "[HD]" if service.lower() == "hidive" else "[CR]"
                        shortened_title = shorten_anime_name(anime_title, max_length=25)
                        display_title = re.sub(r'[^\w\s\-\'.,!?()]', '', shortened_title, flags=re.UNICODE)
                        display_title = re.sub(r'\s+', ' ', display_title).strip()

                        # Use resolution in metadata
                        display_name = f"{prefix} {display_title} - S{season}E{episode} [{resolution}].mkv"
                        # display_name = display_name.encode('ascii', 'ignore').decode('ascii')
                    else:
                        # Fallback to original filename
                        final_filepath = os.path.join(VIDEO_DIR, final_filename)
                    
                    # Never overwrite an older download with the same generated name.
                    if os.path.exists(final_filepath) and os.path.abspath(final_filepath) != os.path.abspath(latest_file):
                        stem, ext = os.path.splitext(final_filepath)
                        final_filepath = f"{stem}_task{task_id}{ext}"
                    if os.path.exists(latest_file):
                        os.rename(latest_file, final_filepath)
                    active_tasks[task_id]['owned_files'].append(final_filepath)
                    renamed_file = final_filepath
                    
                    # Store display name
                    active_tasks[task_id]['display_name'] = display_name
                    logging.info(f"Display name from log: {display_name}")
                    logging.info(f"Disk filename: {os.path.basename(final_filepath)}")
                    
                    # Get cover art
                    if anime_title:
                        cover_url = await asyncio.to_thread(fetch_anilist_cover, anime_title)
                        thumbnail_path = f"{os.path.splitext(final_filepath)[0]}_cover.jpg" if cover_url else None
                        if cover_url and not await asyncio.to_thread(download_cover_image, cover_url, thumbnail_path):
                            thumbnail_path = None
                    else:
                        thumbnail_path = None
                        
                else:
                    renamed_file, thumbnail_path, _, display_name = await asyncio.to_thread(auto_rename_with_anitopy, latest_file, service)
                    # Store display name for later use
                    if not display_name:
                        display_name = os.path.basename(renamed_file)
                    active_tasks[task_id]['display_name'] = display_name
                
                # Track the final renamed path too (the fallback renamer can
                # return a different path from the original aniDL output).
                if renamed_file:
                    active_tasks[task_id]['owned_files'].append(renamed_file)
                if thumbnail_path:
                    active_tasks[task_id]['owned_files'].append(thumbnail_path)

                # --- Subtitle and Chapter Muxing (Conditional) ---
                if is_sign_command:
                    await safe_edit_message(status_message, "✅ Download complete! Muxing subtitles and chapters...", reply_markup=None)
                    
                    # Extract full subtitle for review
                    full_sub_file = f"{os.path.splitext(renamed_file)[0]}_full.ass"
                    full_extract_cmd = [
                        "ffmpeg", "-y", "-i", renamed_file, "-map", "0:s:0", "-c:s", "ass", full_sub_file
                    ]
                    subprocess.run(full_extract_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)
                    
                    sign_sub_file = f"{os.path.splitext(renamed_file)[0]}_sign.ass"
                    if extract_sign_subtitles(renamed_file, sign_sub_file, use_ontop=use_ontop):
                        # Send both .ass files to user for review
                        try:
                            if os.path.exists(full_sub_file) and os.path.getsize(full_sub_file) > 0:
                                await client.send_document(
                                    chat_id=message.chat.id,
                                    document=full_sub_file,
                                    caption="📄 **Full Subtitle (.ass)** — for review"
                                )
                            if os.path.exists(sign_sub_file) and os.path.getsize(sign_sub_file) > 0:
                                await client.send_document(
                                    chat_id=message.chat.id,
                                    document=sign_sub_file,
                                    caption="✍️ **Sign Subtitle (.ass)** — for review"
                                )
                        except Exception as sub_send_err:
                            logging.warning(f"Failed to send subtitle files for review: {sub_send_err}")
                        
                        if os.path.getsize(sign_sub_file) > 0:
                            add_sign_subtitles(renamed_file, sign_sub_file)
                        os.remove(sign_sub_file)
                    
                    # Clean up full sub file
                    if os.path.exists(full_sub_file):
                        os.remove(full_sub_file)
                
                # --- Video Muxing (--vmux): wait for user to send a video file ---
                if use_vmux:
                    active_tasks[task_id]['renamed_file'] = renamed_file

                    existing_video = probe_video_streams(renamed_file)
                    if existing_video:
                        v = existing_video[0]
                        existing_line = f"📁 Downloaded video: **{v['codec'].upper()} {v['width']}x{v['height']}** (will be replaced)\n"
                    else:
                        existing_line = "📁 Downloaded file has **no video** (will be added)\n"

                    skip_keyboard = InlineKeyboardMarkup([[
                        InlineKeyboardButton("⏭ Skip — upload without new video", callback_data=f"vmxs_{task_id}")
                    ]])
                    await safe_edit_message(
                        status_message,
                        "🎬 **Send the video file to mux in**\n\n"
                        f"{existing_line}"
                        "• Supported: `.mkv`, `.mp4`, `.m4v`, `.ts`, `.webm`, `.avi`, `.mov`, `.h264`, `.h265`, `.hevc`\n"
                        "• Only the **video** track is taken from your file.\n"
                        "• Audio, subtitles, fonts and chapters are kept from the download.\n"
                        "• Max size: 2 GB (Telegram limit).\n\n"
                        f"⏰ You have **{VMUX_TIMEOUT // 60} minutes** to send the file.",
                        reply_markup=skip_keyboard
                    )

                    video_future = asyncio.get_event_loop().create_future()
                    active_tasks[task_id]['video_future'] = video_future
                    active_tasks[task_id]['chat_id'] = message.chat.id
                    active_tasks[task_id]['user_id'] = message.from_user.id
                    active_tasks[task_id]['status'] = 'waiting_video_file'

                    video_source_path = None
                    try:
                        # shield() keeps the future alive if we time out while the file is still being received
                        video_source_path = await asyncio.wait_for(asyncio.shield(video_future), timeout=VMUX_TIMEOUT)
                    except asyncio.TimeoutError:
                        if active_tasks[task_id].get('status') == 'receiving_video':
                            # The user sent the file in time; wait for the bot to finish downloading it
                            video_source_path = await video_future
                        else:
                            video_future.cancel()
                            await safe_edit_message(status_message, f"⏰ No video file received ({VMUX_TIMEOUT // 60} min timeout). Continuing without new video.", reply_markup=None)

                    active_tasks[task_id]['status'] = 'muxing_video'
                    if video_source_path:
                        new_video = probe_video_streams(video_source_path)
                        if not new_video:
                            await safe_edit_message(status_message, "⚠️ No video track found in your file. Continuing without new video.", reply_markup=None)
                        else:
                            nv = new_video[0]
                            await safe_edit_message(
                                status_message,
                                f"🔧 Muxing **{nv['codec'].upper()} {nv['width']}x{nv['height']}** video into the file...",
                                reply_markup=None
                            )
                            target_duration = probe_duration(renamed_file)
                            source_duration = probe_duration(video_source_path)
                            ok, mux_msg = await asyncio.get_running_loop().run_in_executor(
                                None, mux_replace_video, renamed_file, video_source_path
                            )
                            if ok:
                                result_text = f"✅ Video muxed successfully! ({nv['codec'].upper()} {nv['width']}x{nv['height']})"
                                if target_duration and source_duration and abs(target_duration - source_duration) > 2:
                                    result_text += (
                                        f"\n\n⚠️ Length mismatch: your video is {progress_utils.human_time(source_duration)}, "
                                        f"the download is {progress_utils.human_time(target_duration)}. Audio/subs may be out of sync."
                                    )
                                await safe_edit_message(status_message, result_text, reply_markup=None)

                                # Update the resolution shown in the Telegram file name
                                if nv.get('height'):
                                    dn = active_tasks[task_id].get('display_name')
                                    if dn:
                                        active_tasks[task_id]['display_name'] = re.sub(r'\b\d{3,4}p\b', f"{nv['height']}p", dn)
                            else:
                                await safe_edit_message(status_message, f"⚠️ Video muxing failed: `{mux_msg}`\nContinuing without new video.", reply_markup=None)

                        if os.path.exists(video_source_path):
                            os.remove(video_source_path)

                # --- Audio Muxing for /smux: wait for user to send audio source file ---
                if is_smux_command:
                    # Store renamed_file so callbacks can access it
                    active_tasks[task_id]['renamed_file'] = renamed_file
                    
                    await safe_edit_message(
                        status_message,
                        "🎧 **Send the audio source file**\n\n"
                        "Supported formats:\n"
                        "📦 Containers: `.mkv`, `.mp4`, `.mka`\n"
                        "🔊 Raw audio: `.aac`, `.eac3`, `.ac3`, `.flac`, `.mp3`, `.dts`, `.m4a`, `.m4s`, `.opus`, `.ogg`\n\n"
                        "• For containers, you can pick which audio tracks to mux.\n"
                        "• For raw audio files, the bot will ask you to specify the language.\n"
                        "• If the source track is **EAC3** and same language exists, it will be **replaced**.\n\n"
                        "⏰ You have **5 minutes** to send the file.",
                        reply_markup=None
                    )
                    
                    # Wait for user to send audio source file
                    file_future = asyncio.get_event_loop().create_future()
                    active_tasks[task_id]['file_future'] = file_future
                    active_tasks[task_id]['chat_id'] = message.chat.id
                    active_tasks[task_id]['user_id'] = message.from_user.id
                    active_tasks[task_id]['status'] = 'waiting_audio_file'
                    
                    try:
                        audio_source_path = await asyncio.wait_for(file_future, timeout=300)
                        
                        # Probe audio tracks from the user-sent file
                        await safe_edit_message(status_message, "🔍 Probing audio tracks from your file...", reply_markup=None)
                        source_audio_tracks = probe_audio_tracks(audio_source_path)
                        
                        # Check if this is a raw audio file
                        raw_audio_exts = ('.aac', '.eac3', '.ec3', '.ac3', '.flac', '.mp3', '.dts', '.m4a', '.m4s', '.opus', '.ogg', '.wav')
                        is_raw_audio = audio_source_path.lower().endswith(raw_audio_exts)
                        
                        # If ffprobe couldn't detect tracks in a raw audio file, create a fallback entry
                        # ffmpeg is more forgiving than ffprobe and can usually still mux the file
                        if not source_audio_tracks and is_raw_audio:
                            ext = os.path.splitext(audio_source_path)[1].lstrip('.').upper()
                            source_audio_tracks = [{
                                'index': 0,
                                'language': 'und',
                                'title': '',
                                'codec': ext
                            }]
                            logging.info(f"ffprobe returned no tracks for raw audio, using fallback: {ext}")
                        
                        if not source_audio_tracks:
                            await safe_edit_message(status_message, "⚠️ No audio tracks found in the sent file. Skipping audio muxing.")
                        else:
                            needs_language = is_raw_audio or all(t['language'] == 'und' for t in source_audio_tracks)
                            
                            if needs_language:
                                # --- Raw audio / unknown language: ask user to pick language ---
                                track = source_audio_tracks[0]
                                codec = track.get('codec', 'unknown').upper()
                                
                                lang_buttons = [
                                    ("jpn", "🇯🇵 Japanese"), ("eng", "🇬🇧 English"),
                                    ("hin", "🇮🇳 Hindi"), ("kor", "🇰🇷 Korean"),
                                    ("chi", "🇨🇳 Chinese"), ("spa", "🇪🇸 Spanish"),
                                    ("fre", "🇫🇷 French"), ("ger", "🇩🇪 German"),
                                    ("por", "🇧🇷 Portuguese"), ("ita", "🇮🇹 Italian"),
                                    ("ara", "🇸🇦 Arabic"), ("rus", "🇷🇺 Russian"),
                                ]
                                buttons = [
                                    InlineKeyboardButton(
                                        label,
                                        callback_data=f"smxl_{task_id}_{code}"
                                    ) for code, label in lang_buttons
                                ]
                                keyboard_rows = [buttons[j:j+3] for j in range(0, len(buttons), 3)]
                                keyboard = InlineKeyboardMarkup(keyboard_rows)
                                
                                lang_text = (
                                    f"🔊 **Audio file detected:** {codec}\n\n"
                                    "Select the language for this audio track:"
                                )
                                target_audio = probe_audio_tracks(renamed_file)
                                if target_audio:
                                    lang_text += "\n\n📁 **Existing audio in downloaded video:**\n"
                                    for i, t in enumerate(target_audio):
                                        lang_text += f"  • {t['language'].upper()} — {t['title'] or t['codec']} ({t.get('codec','').upper()})\n"
                                
                                # Send as new message to avoid edit failures
                                lang_msg = await client.send_message(
                                    chat_id=message.chat.id,
                                    text=lang_text,
                                    reply_markup=keyboard
                                )
                                
                                lang_future = asyncio.get_event_loop().create_future()
                                active_tasks[task_id]['lang_future'] = lang_future
                                active_tasks[task_id]['audio_source_path'] = audio_source_path
                                active_tasks[task_id]['raw_audio_track'] = track
                                active_tasks[task_id]['status'] = 'waiting_lang_select'
                                
                                try:
                                    selected_lang = await asyncio.wait_for(lang_future, timeout=120)
                                    
                                    track_with_lang = dict(track)
                                    track_with_lang['language'] = selected_lang
                                    
                                    await safe_edit_message(
                                        lang_msg,
                                        f"🔧 Muxing **{selected_lang.upper()}** {codec} audio into video...",
                                        reply_markup=None
                                    )
                                    if smart_mux_audio(renamed_file, audio_source_path, [track_with_lang]):
                                        await safe_edit_message(lang_msg, f"✅ Audio muxed successfully! ({selected_lang.upper()} {codec})")
                                    else:
                                        await safe_edit_message(lang_msg, "⚠️ Audio muxing failed. Uploading without custom audio.")
                                except asyncio.TimeoutError:
                                    await safe_edit_message(lang_msg, "⏰ Language selection timed out. Uploading without custom audio.", reply_markup=None)
                            else:
                                # --- Container file with known languages: multi-select flow ---
                                active_tasks[task_id]['source_tracks'] = source_audio_tracks
                                active_tasks[task_id]['selected_indices'] = set()
                                active_tasks[task_id]['audio_source_path'] = audio_source_path
                                
                                text, keyboard = build_track_selection_ui(
                                    source_audio_tracks,
                                    active_tasks[task_id]['selected_indices'],
                                    task_id
                                )
                                target_audio = probe_audio_tracks(renamed_file)
                                if target_audio:
                                    text += "\n📁 **Existing audio in downloaded video:**\n"
                                    for i, t in enumerate(target_audio):
                                        text += f"  • {t['language'].upper()} — {t['title'] or t['codec']} ({t.get('codec','').upper()})\n"
                                
                                # Send as new message to avoid edit failures
                                select_msg = await client.send_message(
                                    chat_id=message.chat.id,
                                    text=text,
                                    reply_markup=keyboard
                                )
                                logging.info(f"Sent track selection message for task {task_id}")
                                
                                audio_future = asyncio.get_event_loop().create_future()
                                active_tasks[task_id]['audio_future'] = audio_future
                                active_tasks[task_id]['select_msg'] = select_msg
                                active_tasks[task_id]['status'] = 'waiting_audio_select'
                                
                                try:
                                    final_selected = await asyncio.wait_for(audio_future, timeout=180)
                                    
                                    if not final_selected:
                                        await safe_edit_message(select_msg, "⚠️ No tracks selected. Uploading without custom audio.", reply_markup=None)
                                    else:
                                        lang_list = ', '.join(s['language'].upper() for s in final_selected)
                                        await safe_edit_message(
                                            select_msg,
                                            f"🔧 Muxing **{lang_list}** audio into video...",
                                            reply_markup=None
                                        )
                                        if smart_mux_audio(renamed_file, audio_source_path, final_selected):
                                            await safe_edit_message(select_msg, f"✅ Audio muxed successfully! ({lang_list})")
                                        else:
                                            await safe_edit_message(select_msg, "⚠️ Audio muxing failed. Uploading without custom audio.")
                                except asyncio.TimeoutError:
                                    await safe_edit_message(select_msg, "⏰ Audio selection timed out (3 min). Uploading without custom audio.", reply_markup=None)
                        
                        # Clean up the downloaded audio source file
                        if os.path.exists(audio_source_path):
                            os.remove(audio_source_path)
                    
                    except asyncio.TimeoutError:
                        await safe_edit_message(status_message, "⏰ No audio file received (5 min timeout). Uploading without custom audio.", reply_markup=None)
                
                if os.path.isfile(CHAPTERS_FILE):
                    mux_result, output_file = mux_with_chapters(renamed_file, CHAPTERS_FILE)
                    if mux_result.returncode == 0:
                        os.remove(renamed_file)
                        renamed_file = output_file
                    else:
                        logging.error(f"Muxing failed: {mux_result.stderr}")
                        await safe_edit_message(status_message, f"⚠️ Muxing with chapters failed. Uploading original file.")
                
                await asyncio.sleep(5)
                
                active_tasks[task_id]['status'] = 'uploading'
                await safe_edit_message(status_message, "📤 Uploading...", reply_markup=None)
                
                try:
                    file_size = os.path.getsize(renamed_file)
                    uploaded_message = None
                    gofile_link = None
                    
                    start_time = time.time()

                    if file_size > 2 * 1024 ** 3: # > 2GB
                        await safe_edit_message(status_message, "⚠️ File is larger than 2GB. Uploading to GoFile...")
                        loop = asyncio.get_running_loop()
                        gofile_link = await loop.run_in_executor(None, upload_to_gofile_sync, renamed_file, status_message, task_id, loop)
                        
                        await safe_edit_message(status_message, f"✅ **Upload complete for task `{task_id}`!**\n\n🔗 **GoFile Link:** {gofile_link}", reply_markup=None)
                        
                        # Send link to DM
                        try:
                            await client.send_message(message.from_user.id, f"✅ **Your file is ready!**\n\n📂 **File:** `{os.path.basename(renamed_file)}`\n🔗 **Link:** {gofile_link}")
                        except Exception as dm_e:
                            logging.error(f"Failed to send DM: {dm_e}")
                            await message.reply_text(f"⚠️ Couldn't send DM. Please start the bot in private chat.")
                    else:
                        # Get display name from task or fallback to basename
                        display_name = active_tasks[task_id].get('display_name', os.path.basename(renamed_file))
                        
                        uploaded_message = await client.send_document(
                            chat_id=message.chat.id,
                            document=renamed_file,
                            file_name=display_name,  # Explicitly set the filename for Telegram display
                            caption=f"`{display_name}`",
                            thumb=thumbnail_path if thumbnail_path and os.path.exists(thumbnail_path) else None,
                            progress=progress,
                            progress_args=(status_message, display_name, start_time, task_id),
                        )
                        await safe_edit_message(status_message, f"✅ **Upload complete for task `{task_id}`!**", reply_markup=None)

                    # The payload is safely delivered (Telegram or GoFile). Only now
                    # may this task's own generated files be deleted.
                    active_tasks[task_id]['upload_success'] = True

                    # --- Database Logging ---
                    user = message.from_user
                    user_info_string = f"{user.first_name}"
                    if user.last_name:
                        user_info_string += f" {user.last_name}"
                    if user.username:
                        user_info_string += f" (@{user.username})"

                    user_link = f"tg://user?id={user.id}"
                    
                    db_log_caption = (
                        f"**New Download!**\n"
                        f"**User:** [{user_info_string}]({user_link})\n"
                        f"**File:** `{os.path.basename(renamed_file)}`\n"
                    )
                    
                    if uploaded_message:
                        db_log_caption += f"**Message Link:** [Link to file]({uploaded_message.link})"
                        await send_log_message(db_log_caption, file_id=uploaded_message.document.file_id)
                    elif gofile_link:
                        db_log_caption += f"**GoFile Link:** {gofile_link}"
                        await send_log_message(db_log_caption)

                    # Log to MongoDB
                    log_data = {
                        "user_id": user.id,
                        "username": user.username if user.username else None,
                        "first_name": user.first_name,
                        "last_name": user.last_name,
                        "user_link": user_link,
                        "file_name": os.path.basename(renamed_file),
                        "file_id": uploaded_message.document.file_id if uploaded_message else None,
                        "gofile_link": gofile_link,
                        "timestamp": time.time(),
                        "status": "completed"
                    }
                    insert_log_to_db(log_data)
                    
                    if renamed_file and os.path.exists(renamed_file):
                        os.remove(renamed_file)
                    if thumbnail_path and os.path.exists(thumbnail_path):
                        os.remove(thumbnail_path)

                except asyncio.CancelledError:
                    await safe_edit_message(status_message, f"❌ **Upload cancelled for task `{task_id}`.**", reply_markup=None)
                except Exception as e:
                    if str(e) == "Cancelled":
                        await safe_edit_message(status_message, f"❌ **Upload cancelled for task `{task_id}`.**", reply_markup=None)
                    else:
                        logging.error(f"Error during upload for task `{task_id}`: {e}")
                        await safe_edit_message(status_message, f"❌ Error during upload for task `{task_id}`: {e}", reply_markup=None)
            else:
                await safe_edit_message(status_message, f"❌ No .mkv files found in the videos directory for task `{task_id}`.", reply_markup=None)
        else:
            stderr = "Error details not available from stdout/stderr, check log file."
            if os.path.exists(log_file_path):
                with open(log_file_path, "r", encoding="utf-8") as f:
                    stderr = f.read()
            logging.error(f"Download command failed for task `{task_id}`: {stderr}")
            telegram_error = stderr[-MAX_TELEGRAM_ERROR_CHARS:]
            if len(stderr) > MAX_TELEGRAM_ERROR_CHARS:
                telegram_error = "… earlier output omitted …\n" + telegram_error
            await safe_edit_message(status_message, f"❌ Error during download for task `{task_id}`:\n{telegram_error}", reply_markup=None)
    except asyncio.CancelledError:
        await safe_edit_message(status_message, f"❌ **Task `{task_id}` was cancelled.**", reply_markup=None)
    except Exception as e:
        logging.error(f"Unexpected error for task `{task_id}`: {e}")
        await safe_edit_message(status_message, f"❌ An unexpected error occurred for task `{task_id}`: {e}", reply_markup=None)
    finally:
        # Remove only this task's log. Never wipe other log files.
        try:
            if os.path.isfile(log_file_path):
                os.remove(log_file_path)
        except (OSError, UnboundLocalError) as e:
            logging.warning(f"Could not remove task log: {e}")

        if task_id in active_tasks:
            task_info = active_tasks[task_id]
            if task_info.get('upload_success'):
                # Delete only files created by this task, and only after a
                # confirmed Telegram upload or successful GoFile upload.
                for file_path in set(task_info.get('owned_files', [])):
                    try:
                        if os.path.isfile(file_path):
                            os.remove(file_path)
                    except OSError as e:
                        logging.error(f"Could not clean uploaded task file {file_path}: {e}")
            else:
                logging.warning(
                    f"Keeping task {task_id} output because delivery was not confirmed. "
                    "Files are left in place for recovery."
                )
            auto_job = task_info.get('auto_job')
            if auto_job:
                try:
                    auto_download.mark_job_result(auto_job, bool(task_info.get('upload_success')))
                except Exception as e:
                    logging.error(f"Failed to update automatic episode state: {e}")
            del active_tasks[task_id]

def ensure_download_worker():
    """Start exactly one serial worker, even when several auto jobs arrive together."""
    global worker_running
    if not worker_running:
        worker_running = True
        asyncio.create_task(download_worker())


async def download_worker():
    """Worker function to process items from the download queue."""
    global worker_running
    worker_running = True
    logging.info("Download worker started.")

    while worker_running:
        try:
            task_id, message, anime_id, other_options = await download_queue.get()
            
            if active_tasks.get(task_id, {}).get('status') == 'cancelled':
                logging.info(f"Skipping cancelled task `{task_id}`.")
                await message.reply_text(f"✅ Task `{task_id}` was already cancelled and will be skipped.")
                task_info = active_tasks.get(task_id, {})
                if task_info.get('auto_job'):
                    auto_download.mark_job_result(task_info['auto_job'], False)
                download_queue.task_done()
                if task_id in active_tasks:
                    del active_tasks[task_id]
                continue

            await process_download_task(app, message, anime_id, other_options, task_id)
            download_queue.task_done()
        except asyncio.CancelledError:
            logging.info("Download worker was cancelled.")
            break
        except Exception as e:
            logging.error(f"Error in download worker: {e}")
            download_queue.task_done()
            
    worker_running = False
    logging.info("Download worker stopped.")

@app.on_message(filters.command("permit"))
async def permit_user(client, message):
    """Allows the owner or admin to add a new user to the permitted list."""
    if message.from_user.id not in [OWNER_ID] + ADMIN_IDS:
        await message.reply_text("❌ You do not have permission to use this command.")
        return
    if len(message.command) < 2:
        await message.reply_text("Usage: /permit [user_id]")
        return
    
    try:
        user_id = int(message.command[1])
        if add_permitted_user(user_id):
            await message.reply_text(f"✅ User `{user_id}` has been added to the permitted list.")
            await send_log_message(f"**Permit Command Used:**\nUser `{message.from_user.id}` permitted `{user_id}`.")
        else:
            await message.reply_text(f"⚠️ User `{user_id}` is already in the permitted list.")
    except ValueError:
        await message.reply_text("❌ Invalid user ID. Please provide a valid integer.")

@app.on_message(filters.command("unpermit"))
async def unpermit_user(client, message):
    """Allows the owner or admin to remove a user from the permitted list."""
    if message.from_user.id not in [OWNER_ID] + ADMIN_IDS:
        await message.reply_text("❌ You do not have permission to use this command.")
        return
    if len(message.command) < 2:
        await message.reply_text("Usage: /unpermit [user_id]")
        return
    
    try:
        user_id = int(message.command[1])
        if remove_permitted_user(user_id):
            await message.reply_text(f"✅ User `{user_id}` has been removed from the permitted list.")
            await send_log_message(f"**Unpermit Command Used:**\nUser `{message.from_user.id}` unpermitted `{user_id}`.")
        else:
            await message.reply_text(f"⚠️ User `{user_id}` is not in the permitted list.")
    except ValueError:
        await message.reply_text("❌ Invalid user ID. Please provide a valid integer.")

@app.on_message(filters.command("gitpull"))
async def gitpull_command(client, message):
    if not is_admin(message.from_user.id):
        await message.reply_text("Admin only.")
        return
    update_dir = os.path.abspath(os.getenv("GIT_UPDATE_DIR", BASE_DIR))
    if not os.path.isdir(os.path.join(update_dir, ".git")):
        await message.reply_text("No Git checkout at " + update_dir + ". Configure GIT_UPDATE_DIR with /bash env set.")
        return
    status = await message.reply_text("Checking Git working tree...")
    try:
        def run_git(args):
            return subprocess.run(["git", "-C", update_dir] + args, capture_output=True, text=True, timeout=120, check=False)
        branch = run_git(["branch", "--show-current"])
        if branch.returncode or branch.stdout.strip() != "feature/range-support-stability":
            raise RuntimeError("Checkout must be on feature/range-support-stability. Current: " + branch.stdout.strip())
        # Protect tracked local edits, but allow unrelated untracked runtime/assets files.
        # Git itself will refuse a pull if an incoming tracked file would overwrite an untracked path.
        unstaged = run_git(["diff", "--quiet"])
        staged = run_git(["diff", "--cached", "--quiet"])
        if unstaged.returncode not in (0, 1) or staged.returncode not in (0, 1):
            raise RuntimeError("Could not verify tracked Git changes. No files were changed.")
        if unstaged.returncode == 1 or staged.returncode == 1:
            raise RuntimeError("Tracked files have local modifications. Commit or safely back them up before updating.")
        fetched = run_git(["fetch", "origin", "feature/range-support-stability"])
        if fetched.returncode:
            raise RuntimeError(fetched.stderr.strip() or "Git fetch failed.")
        pulled = run_git(["pull", "--ff-only", "origin", "feature/range-support-stability"])
        if pulled.returncode:
            raise RuntimeError(pulled.stderr.strip() or "Fast-forward pull failed.")
        await safe_edit_message(status, "Git update complete in " + update_dir + ". " + (pulled.stdout.strip() or "Already up to date.") + "\nRestart the bot to load changes.")
    except Exception as e:
        logging.exception("Git update failed.")
        await safe_edit_message(status, "Git update stopped safely: " + str(e)[:2200])


@app.on_message(filters.command("bash"))
async def bash_command(client, message):
    if not is_admin(message.from_user.id):
        await message.reply_text("Admin only.")
        return
    args = message.command[1:]
    if not args or args[0].lower() == "help":
        await message.reply_text("/bash env list\n/bash env get KEY\n/bash env set KEY VALUE\nArbitrary shell execution is disabled. Use /gitpull for updates.")
        return
    if args[0].lower() != "env":
        await message.reply_text("Usage: /bash env list | /bash env get KEY | /bash env set KEY VALUE")
        return
    from dotenv import dotenv_values
    values = dotenv_values(ENV_FILE)
    action = args[1].lower() if len(args) > 1 else "list"
    if action == "list":
        lines = ["Editable .env settings:"]
        for key in sorted(ENV_EDITABLE_KEYS):
            value = values.get(key)
            if value is None:
                continue
            if any(secret in key for secret in ("TOKEN", "HASH", "URL")):
                value = "[hidden]"
            lines.append(key + " = " + str(value)[:160])
        await message.reply_text("\n".join(lines))
        return
    if action == "get":
        if len(args) != 3 or args[2].upper() not in ENV_EDITABLE_KEYS:
            await message.reply_text("Usage: /bash env get KEY")
            return
        key = args[2].upper()
        value = values.get(key)
        if value is None:
            await message.reply_text(key + " is not set.")
        elif any(secret in key for secret in ("TOKEN", "HASH", "URL")):
            await message.reply_text(key + " is set; value hidden.")
        else:
            await message.reply_text(key + " = " + str(value)[:180])
        return
    if action == "set":
        if message.chat.type != "private":
            await message.reply_text("For safety, edit .env settings only in a private chat with the bot.")
            return
        raw = message.text.split(maxsplit=3)
        if len(raw) != 4:
            await message.reply_text("Usage: /bash env set KEY VALUE")
            return
        key, value = raw[2].upper(), raw[3].strip()
        if key not in ENV_EDITABLE_KEYS:
            await message.reply_text("That setting is not editable through Telegram.")
            return
        if not value or "\n" in value or "\r" in value or len(value) > 2000:
            await message.reply_text("Value is empty, too long, or contains a newline.")
            return
        if os.path.exists(ENV_FILE):
            shutil.copy2(ENV_FILE, ENV_FILE + ".bak")
        set_key(ENV_FILE, key, value, quote_mode="always")
        await message.reply_text("Updated " + key + " in .env. Backup: .env.bak. Restart the bot for changes to take effect. Secret values are never echoed.")
        return
    await message.reply_text("Usage: /bash env list | /bash env get KEY | /bash env set KEY VALUE")


@app.on_message(filters.command("upload"))
async def upload_asset_command(client, message):
    if not is_admin(message.from_user.id):
        await message.reply_text("Admin only.")
        return
    if message.chat.type != "private":
        await message.reply_text("For safety, upload assets in a private chat with the bot.")
        return
    args = message.command[1:]
    if len(args) != 1 or args[0].lower() not in ASSET_UPLOAD_DIRS:
        await message.reply_text("Usage: /upload widevine or /upload playready")
        return
    folder = args[0].lower()
    pending_asset_uploads[(message.chat.id, message.from_user.id)] = folder
    await message.reply_text("Send one file now. It will be saved in " + folder + "/. Existing files will not be overwritten.")


@app.on_message(filters.document & filters.private & filters.create(
    lambda _, __, msg: msg.from_user is not None and (msg.chat.id, msg.from_user.id) in pending_asset_uploads
))
async def receive_asset_upload(client, message):
    key = (message.chat.id, message.from_user.id)
    if not is_admin(message.from_user.id):
        pending_asset_uploads.pop(key, None)
        return
    media = message.document
    if not media or not media.file_name:
        await message.reply_text("Send the asset as a document with a filename.")
        return
    if (media.file_size or 0) > MAX_ASSET_UPLOAD_BYTES:
        pending_asset_uploads.pop(key, None)
        await message.reply_text("File exceeds the 250 MB limit.")
        return
    folder = pending_asset_uploads.get(key)
    if folder not in ASSET_UPLOAD_DIRS:
        return
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(media.file_name))
    if not filename or filename in (".", ".."):
        await message.reply_text("Invalid filename.")
        return
    destination_dir = os.path.abspath(os.path.join(BASE_DIR, ASSET_UPLOAD_DIRS[folder]))
    os.makedirs(destination_dir, mode=0o700, exist_ok=True)
    destination = os.path.abspath(os.path.join(destination_dir, filename))
    if os.path.commonpath([destination_dir, destination]) != destination_dir:
        await message.reply_text("Invalid destination.")
        return
    if os.path.exists(destination):
        await message.reply_text("A file with that name already exists; rename it first. Existing assets are never overwritten.")
        return
    status = await message.reply_text("Receiving " + filename + "...")
    try:
        downloaded = await message.download(file_name=destination)
        if not downloaded or not os.path.isfile(destination):
            raise RuntimeError("Telegram download did not produce a file.")
        os.chmod(destination, 0o600)
        pending_asset_uploads.pop(key, None)
        await safe_edit_message(status, "Saved " + filename + " to " + folder + "/.")
    except Exception as e:
        try:
            if os.path.isfile(destination):
                os.remove(destination)
        except OSError:
            pass
        logging.exception("Asset upload failed.")
        await safe_edit_message(status, "Upload failed: " + str(e)[:700])


@app.on_message(filters.command("start"))
async def start_command(client, message):
    """Sends a welcome message with an interactive button menu."""
    if is_permitted(message.from_user.id):
        ensure_auto_monitor()
    welcome_text = (
        "🎬 **Welcome to ANILA!**\n\n"
        "Your advanced anime download assistant for Crunchyroll and HIDIVE.\n\n"
        "📥 **Download Commands:**\n"
        "• `/anidl` - Crunchyroll download\n"
        "• `/hidive` - HIDIVE download\n"
        "• `/sign` - Sign subtitles only\n"
        "• `/smux` - Sign subs + audio muxing\n"
        "• `/animux` - Normal download + audio muxing\n\n"
        "🤖 Tap below to see quick help or manage the queue."
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📥 Crunchyroll", callback_data="menu_cr"),
            InlineKeyboardButton("📥 HIDIVE", callback_data="menu_hd")
        ],
        [
            InlineKeyboardButton("✍️ Sign Subs", callback_data="menu_sign"),
            InlineKeyboardButton("🎧 Audio Mux", callback_data="menu_mux")
        ],
        [
            InlineKeyboardButton("📋 Queue", callback_data="menu_queue"),
            InlineKeyboardButton("❓ Help", callback_data="menu_help")
        ]
    ])

    await message.reply_text(welcome_text, reply_markup=keyboard)


@app.on_message(filters.command("help"))
async def help_command(client, message):
    """Sends a help message with command reference and navigation buttons."""
    help_text = (
        "❓ **Help - Command Reference**\n\n"
        "Choose a button below for the full Crunchyroll, HIDIVE, sign-subtitle or muxing guide.\n\n"
        "📥 **Download Commands**\n"
        "`/anidl [id]` - Download from Crunchyroll\n"
        "`/hidive [id]` - Download from HIDIVE\n"
        "`/sign [id]` - Download with sign subtitles only\n"
        "`/sign [id] --ontop` - Include 'On Top' style matching\n"
        "`/smux [id]` - Download with sign subs + audio muxing\n"
        "`/animux [id]` - Download + audio mux (no sign subs)\n"
        "`--vmux` - Add to any command to mux in your own video file after download\n\n"
        "📋 **Queue Management**\n"
        "`/queue` - View download queue\n"
        "`/cancel [task_id]` - Cancel a task by ID\n"
        "`/auto` - Manage automatic episode and dub monitoring\n\n"
        "🛠 **Admin Maintenance**\n"
        "`/gitpull` - Safely fast-forward the configured Git branch\n"
        "`/bash` - Restricted .env editor (no arbitrary shell)\n"
        "`/upload widevine` or `/upload playready` - Upload assets to their folders\n\n"
        "📊 **Information**\n"
        "`/stats` - View download statistics\n\n"
        "👤 **Admin Only**\n"
        "`/permit [user_id]` - Add user to allowed list\n"
        "`/unpermit [user_id]` - Remove user from list\n"
        "`/broadcast [msg]` - Send announcement to all users"
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📥 CR", callback_data="help_cr"),
            InlineKeyboardButton("📥 HD", callback_data="help_hd")
        ],
        [
            InlineKeyboardButton("✍️ Sign", callback_data="help_sign"),
            InlineKeyboardButton("🎧 Mux", callback_data="help_mux")
        ],
        [
            InlineKeyboardButton("🔙 Back", callback_data="help_back")
        ]
    ])

    await message.reply_text(help_text, reply_markup=keyboard)


class AutoQueueMessage:
    """Minimal message-compatible context for routing automatic jobs through the normal worker."""
    def __init__(self, chat_id: int, user_id: int, service: str):
        self.chat = SimpleNamespace(id=chat_id)
        self.from_user = SimpleNamespace(
            id=user_id, first_name="ANILA Auto", last_name=None, username=None
        )
        self.command = ["hidive" if service == "hidive" else "anidl"]

    async def reply_text(self, text, **kwargs):
        return await app.send_message(self.chat.id, text, **kwargs)


def enqueue_auto_job(job: Dict[str, Any]) -> bool:
    global task_counter
    if len(active_tasks) >= MAX_QUEUE_SIZE:
        auto_download.mark_job_result(job, False)
        logging.warning("Automatic queue full; episode will be retried on the next catalogue scan.")
        return False

    task_id = task_counter
    task_counter += 1
    service = job["service"]
    message = AutoQueueMessage(job["chat_id"], job["user_id"], service)
    dub_args = ["jpn", "eng"] if service == "hidive" else ["jpn", "eng", "hin"]
    options = "--dubLang " + " ".join(dub_args) + " --dlsubs all"
    active_tasks[task_id] = {
        "message": message, "status": "queued", "user_id": job["user_id"],
        "auto_job": job, "upload_success": False,
    }
    download_queue.put_nowait((task_id, message, job["series_id"], options))
    ensure_download_worker()
    logging.info(
        "Queued automatic %s episode %s S%sE%s (%s).",
        service, job["series_title"], job["season_number"], job["episode_number"], job["kind"]
    )
    return True


async def scan_auto_subscriptions(chat_id: Optional[int] = None) -> Tuple[int, int]:
    """Refresh provider catalogues and enqueue new episodes or newly published dubs."""
    subscriptions = await asyncio.to_thread(auto_download.list_subscriptions, chat_id)
    queued = 0
    checked = 0
    for sub in subscriptions:
        try:
            catalogue = await asyncio.to_thread(
                auto_download.fetch_catalogue, sub["service"], sub["series_id"]
            )
            jobs = await asyncio.to_thread(auto_download.apply_catalogue, sub, catalogue)
            checked += 1
            for job in jobs:
                if enqueue_auto_job(job):
                    queued += 1
        except Exception as e:
            logging.warning(
                "Automatic catalogue check failed for subscription %s (%s): %s",
                sub["id"], sub["series_id"], e
            )
    return checked, queued


async def auto_monitor_loop():
    """Persistent polling loop; the SQLite subscription list survives bot restarts."""
    while True:
        try:
            checked, queued = await scan_auto_subscriptions()
            if checked:
                logging.info("Automatic monitor checked %s subscriptions; queued %s jobs.", checked, queued)
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.exception("Automatic monitor iteration failed.")
        await asyncio.sleep(auto_download.CHECK_INTERVAL)


def ensure_auto_monitor():
    global auto_monitor_task
    if auto_monitor_task is None or auto_monitor_task.done():
        auto_monitor_task = asyncio.create_task(auto_monitor_loop())


@app.on_message(filters.command("auto"))
async def auto_command(client, message):
    """Manage persistent automatic episode subscriptions."""
    if not is_permitted(message.from_user.id):
        await message.reply_text("❌ You are not authorized to use this bot.")
        return

    ensure_auto_monitor()
    args = message.command[1:]
    if not args:
        subs = await asyncio.to_thread(auto_download.list_subscriptions, message.chat.id)
        lines = [
            "🤖 **Automatic episode monitor**",
            "",
            "Add a show: `/auto add cr SERIES_ID`",
            "Add HIDIVE: `/auto add hd SERIES_ID`",
            "List: `/auto list`",
            "Repair existing catalogue baseline: `/auto baseline ID`",
            "Remove: `/auto remove ID`",
            "Check now: `/auto check`",
            "",
            "New subscriptions use the current catalogue as a baseline; only future episodes are downloaded.",
            "English/Hindi dub updates are checked later (HIDIVE checks English only).",
            f"Polling interval: {auto_download.CHECK_INTERVAL // 60} minutes.",
        ]
        if subs:
            lines += ["", "**Monitoring:**"]
            lines += [f"#{x['id']} · {x['title']} ({x['service']})" for x in subs]
        await message.reply_text("\n".join(lines))
        return

    action = args[0].lower()
    if action == "add":
        if len(args) != 3 or args[1].lower() not in ("cr", "crunchy", "crunchyroll", "hd", "hidive"):
            await message.reply_text("Usage: `/auto add cr SERIES_ID` or `/auto add hd SERIES_ID`")
            return
        service = "hidive" if args[1].lower() in ("hd", "hidive") else "crunchy"
        series_id = args[2].strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{3,64}", series_id):
            await message.reply_text("❌ That series ID format doesn't look valid.")
            return
        status = await message.reply_text("🔎 Checking the authenticated provider catalogue…")
        try:
            catalogue = await asyncio.to_thread(auto_download.fetch_catalogue, service, series_id)
            sub_id = await asyncio.to_thread(
                auto_download.add_subscription, service, catalogue, message.chat.id, message.from_user.id
            )
            episode_count = sum(
                len(season["episodes"]) for season in catalogue["seasons"]
            )
            await safe_edit_message(
                status,
                f"✅ **Monitoring added**\n\n{catalogue['title']} · {service}\n"
                f"Existing episodes recorded as baseline: {episode_count}\n"
                "Only newly released episodes will be downloaded. Later English/Hindi dub updates will be checked automatically."
            )
        except Exception as e:
            logging.exception("Could not add automatic subscription.")
            await safe_edit_message(status, f"❌ Could not add this show: {str(e)[:900]}")
        return

    if action == "baseline":
        if len(args) != 2 or not args[1].isdigit():
            await message.reply_text("Usage: `/auto baseline ID`")
            return
        subscription_id = int(args[1])
        subs = await asyncio.to_thread(auto_download.list_subscriptions, message.chat.id)
        sub = next((item for item in subs if item["id"] == subscription_id), None)
        if not sub:
            await message.reply_text("❌ Subscription not found in this chat.")
            return
        busy = [
            task_info for task_info in active_tasks.values()
            if (task_info.get("auto_job") or {}).get("subscription_id") == subscription_id
            and task_info.get("status") not in ("cancelled", "completed", "failed")
        ]
        if busy:
            await message.reply_text(
                f"⚠️ This subscription has {len(busy)} active/queued job(s). "
                "Cancel or let them finish, then run the baseline command again."
            )
            return
        status = await message.reply_text("🔎 Refreshing the current catalogue and repairing its baseline…")
        try:
            catalogue = await asyncio.to_thread(
                auto_download.fetch_catalogue, sub["service"], sub["series_id"]
            )
            added = await asyncio.to_thread(auto_download.backfill_baseline, sub, catalogue)
            await safe_edit_message(
                status,
                f"✅ **Baseline repaired** for {catalogue['title']}\n"
                f"New episode records added: {added}\n"
                "Current catalogue episodes are now treated as existing; downloaded records were preserved."
            )
        except Exception as e:
            logging.exception("Could not repair automatic subscription baseline.")
            await safe_edit_message(status, f"❌ Baseline repair failed: {str(e)[:700]}")
        return

    if action == "list":
        subs = await asyncio.to_thread(auto_download.list_subscriptions, message.chat.id)
        if not subs:
            await message.reply_text("There are no automatic subscriptions in this chat.")
        else:
            lines = ["📚 **Automatic subscriptions**"]
            lines += [f"#{x['id']} · **{x['title']}** ({x['service']}) · `{x['series_id']}`" for x in subs]
            await message.reply_text("\n".join(lines))
        return

    if action == "remove":
        if len(args) != 2 or not args[1].isdigit():
            await message.reply_text("Usage: `/auto remove ID`")
            return
        subscription_id = int(args[1])
        removed = await asyncio.to_thread(
            auto_download.remove_subscription, subscription_id, message.chat.id
        )
        if removed:
            # Stop queued jobs for this subscription; an already-running download
            # is allowed to finish safely and will not recreate the removed record.
            for task_info in active_tasks.values():
                job = task_info.get("auto_job")
                if job and job.get("subscription_id") == subscription_id and task_info.get("status") == "queued":
                    task_info["status"] = "cancelled"
        await message.reply_text("✅ Subscription removed. Queued jobs were cancelled." if removed else "❌ Subscription not found in this chat.")
        return

    if action == "check":
        status = await message.reply_text("🔄 Checking subscribed provider catalogues…")
        checked, queued = await scan_auto_subscriptions(message.chat.id)
        await safe_edit_message(status, f"✅ Checked {checked} subscription(s); queued {queued} new episode/dub job(s).")
        return

    await message.reply_text("Unknown /auto action. Send /auto to see the commands.")


@app.on_message(filters.command(["anidl", "sign", "hidive", "smux", "animux"]))
async def add_to_queue(client, message):
    """Adds a new download task to the queue."""
    global task_counter
    if not is_permitted(message.from_user.id):
        await message.reply_text("❌ You are not authorized to use this bot.")
        return

    if len(active_tasks) >= MAX_QUEUE_SIZE:
        await message.reply_text(
            f"⚠️ The download queue is full ({MAX_QUEUE_SIZE} active/queued tasks). Please try again later."
        )
        return

    if len(message.command) < 2:
        await message.reply_text(f"Usage: /{message.command[0]} [anime_id] [other_options].")
        return

    anime_id = message.command[1]
    other_options = ' '.join(message.command[2:])

    # Auto-add --hidive flag for /hidive command
    if message.command[0].lower() == "hidive" and "--hidive" not in other_options.lower():
        other_options = f"--hidive {other_options}".strip()

    user = message.from_user
    user_info_string = f"{user.first_name}"
    if user.last_name:
        user_info_string += f" {user.last_name}"
    if user.username:
        user_info_string += f" (@{user.username})"

    user_link = f"tg://user?id={user.id}"

    task_id = task_counter
    task_counter += 1

    await download_queue.put((task_id, message, anime_id, other_options))
    active_tasks[task_id] = {'message': message, 'status': 'queued', 'user_id': message.from_user.id}

    queue_size = download_queue.qsize()
    await message.reply_text(f"✅ **Task added to queue.** Your task ID is `{task_id}`. You are at position {queue_size}.")

    log_text = (
        f"**Download Command Used:**\n"
        f"**User:** [{user_info_string}]({user_link})\n"
        f"**Command:** `/{message.command[0]}`\n"
        f"**Anime ID:** `{anime_id}`\n"
        f"**Options:** `{other_options}`"
    )
    await send_log_message(log_text)

    ensure_download_worker()

@app.on_message((filters.document | filters.video | filters.audio) & filters.create(
    lambda _, __, msg: any(
        t.get('status') == 'waiting_audio_file' and
        t.get('chat_id') == msg.chat.id and
        t.get('user_id') == msg.from_user.id
        for t in active_tasks.values()
    )
))
async def handle_audio_source_file(client, message):
    """Handles receiving an audio source file for /smux command.
    
    Accepts document, video, and audio message types so that files like .mkv
    (which Telegram may send as video) and .mp3/.m4a (sent as audio) are caught.
    Works in both private and group chats.
    """
    if not is_permitted(message.from_user.id):
        return
    
    # Find a task waiting for audio file from this user/chat
    matching_task_id = None
    for tid, tinfo in active_tasks.items():
        if (tinfo.get('status') == 'waiting_audio_file' and
            tinfo.get('chat_id') == message.chat.id and
            tinfo.get('user_id') == message.from_user.id):
            matching_task_id = tid
            break
    
    if matching_task_id is None:
        return  # No task waiting, ignore
    
    # Extract file metadata from whichever media type Telegram used
    media = message.document or message.video or message.audio
    if not media:
        return
    
    file_name = getattr(media, 'file_name', None) or ""
    
    # If Telegram didn't preserve the filename (common for video/audio),
    # build one from the mime_type
    if not file_name:
        mime = getattr(media, 'mime_type', '') or ''
        mime_ext_map = {
            'video/x-matroska': '.mkv', 'video/mp4': '.mp4',
            'audio/aac': '.aac', 'audio/x-eac3': '.eac3', 'audio/eac3': '.eac3',
            'audio/ac3': '.ac3', 'audio/flac': '.flac', 'audio/mpeg': '.mp3',
            'audio/mp4': '.m4a', 'audio/ogg': '.ogg', 'audio/opus': '.opus',
            'audio/x-wav': '.wav', 'audio/wav': '.wav', 'audio/x-ms-wma': '.wma',
            'audio/x-matroska': '.mka', 'audio/x-m4s': '.m4s', 'video/x-m4s': '.m4s',
            'video/iso.segment': '.m4s'
        }
        ext = mime_ext_map.get(mime, '')
        if not ext and '/' in mime:
            ext = '.' + mime.split('/')[-1]
        file_name = f"smux_source_{matching_task_id}{ext}"
    
    allowed_exts = ('.mkv', '.mp4', '.mka', '.aac', '.eac3', '.ec3', '.ac3', '.flac', '.mp3', '.dts', '.m4a', '.m4s', '.opus', '.ogg', '.wav', '.webm', '.ts', '.avi')
    if not file_name.lower().endswith(allowed_exts):
        await message.reply_text(
            "⚠️ Unsupported file format.\n\n"
            "Supported formats:\n"
            "📦 Containers: `.mkv`, `.mp4`, `.mka`, `.webm`, `.ts`, `.avi`\n"
            "🔊 Audio: `.aac`, `.eac3`, `.ac3`, `.flac`, `.mp3`, `.dts`, `.m4a`, `.m4s`, `.opus`, `.ogg`, `.wav`"
        )
        return
    
    task_info = active_tasks[matching_task_id]
    status_message = task_info.get('status_message')
    
    await safe_edit_message(status_message, f"📥 Downloading your audio file: `{file_name}`...")
    
    try:
        safe_file_name = re.sub(r'[^A-Za-z0-9._-]', '_', os.path.basename(file_name))
        audio_source_path = os.path.join(VIDEO_DIR, f"smux_audio_{matching_task_id}_{safe_file_name}")
        await message.download(file_name=audio_source_path)
        
        file_future = task_info.get('file_future')
        if file_future and not file_future.done():
            file_future.set_result(audio_source_path)
            await message.reply_text(f"✅ Audio file received: `{file_name}`")
        else:
            await message.reply_text("❌ No task waiting for this file or it has expired.")
            if os.path.exists(audio_source_path):
                os.remove(audio_source_path)
    except Exception as e:
        logging.error(f"Error downloading audio source file: {e}")
        await message.reply_text(f"❌ Failed to download the file: {e}")


@app.on_message((filters.document | filters.video) & filters.create(
    lambda _, __, msg: msg.from_user is not None and any(
        t.get('status') == 'waiting_video_file' and
        t.get('chat_id') == msg.chat.id and
        t.get('user_id') == msg.from_user.id
        for t in active_tasks.values()
    )
))
async def handle_video_source_file(client, message):
    """Handles receiving a video file for the --vmux flag."""
    if not is_permitted(message.from_user.id):
        return

    matching_task_id = None
    for tid, tinfo in active_tasks.items():
        if (tinfo.get('status') == 'waiting_video_file' and
            tinfo.get('chat_id') == message.chat.id and
            tinfo.get('user_id') == message.from_user.id):
            matching_task_id = tid
            break
    if matching_task_id is None:
        return

    media = message.document or message.video
    if not media:
        return

    file_name = getattr(media, 'file_name', None) or ""
    if not file_name:
        mime = getattr(media, 'mime_type', '') or ''
        mime_ext_map = {
            'video/x-matroska': '.mkv', 'video/mp4': '.mp4', 'video/x-m4v': '.m4v',
            'video/mp2t': '.ts', 'video/webm': '.webm', 'video/x-msvideo': '.avi',
            'video/quicktime': '.mov',
        }
        file_name = f"vmux_source_{matching_task_id}{mime_ext_map.get(mime, '.mkv')}"

    allowed_exts = ('.mkv', '.mp4', '.m4v', '.ts', '.webm', '.avi', '.mov', '.h264', '.264', '.h265', '.265', '.hevc')
    if not file_name.lower().endswith(allowed_exts):
        await message.reply_text(
            "⚠️ Unsupported video format.\n\n"
            "Supported: `.mkv`, `.mp4`, `.m4v`, `.ts`, `.webm`, `.avi`, `.mov`, `.h264`, `.h265`, `.hevc`"
        )
        return

    task_info = active_tasks[matching_task_id]
    status_message = task_info.get('status_message')
    video_future = task_info.get('video_future')
    task_info['status'] = 'receiving_video'

    # Keep only safe characters in the on-disk name
    safe_name = re.sub(r'[^A-Za-z0-9._-]', '_', file_name)
    video_source_path = os.path.abspath(os.path.join(VIDEO_DIR, f"vmux_video_{matching_task_id}_{safe_name}"))
    total_size = getattr(media, 'file_size', 0) or 0
    start_time = time.time()
    last_edit = {'t': 0.0}

    async def download_progress(current, total):
        now = time.time()
        if now - last_edit['t'] < 5 and current != total:
            return
        last_edit['t'] = now
        total = total or total_size
        pct = (current / total * 100) if total else 0
        elapsed = now - start_time
        speed = current / elapsed if elapsed > 0 else 0
        await safe_edit_message(
            status_message,
            f"📥 **Receiving your video:** `{file_name}`\n"
            f"{progress_utils.render_anime_bar(pct, width=15)}\n"
            f"{pct:.1f}% — {current / 1024 ** 2:.1f} / {total / 1024 ** 2:.1f} MB — {speed / 1024 ** 2:.2f} MB/s",
            reply_markup=None
        )

    try:
        downloaded_path = await message.download(file_name=video_source_path, progress=download_progress)
        if video_future and not video_future.done():
            video_future.set_result(downloaded_path or video_source_path)
            await message.reply_text(f"✅ Video file received: `{file_name}`")
        else:
            await message.reply_text("❌ No task waiting for this file or it has expired.")
            if os.path.exists(video_source_path):
                os.remove(video_source_path)
    except Exception as e:
        logging.error(f"Error downloading video source file: {e}")
        await message.reply_text(f"❌ Failed to download the video file: {e}")
        if video_future and not video_future.done():
            video_future.set_result(None)


@app.on_callback_query(filters.regex(r"^vmxs_(\d+)$"))
async def vmux_skip_callback(client, callback_query: CallbackQuery):
    """Skips the --vmux step and continues the task without a new video."""
    task_id = int(callback_query.matches[0].group(1))
    task_info = active_tasks.get(task_id)
    if not task_info or task_info.get('status') != 'waiting_video_file':
        await callback_query.answer("❌ Task not found or not waiting for a video.")
        return
    if not can_manage_task(task_info, callback_query.from_user.id):
        await callback_query.answer("❌ You can only use controls on your own tasks. Admins can manage any task.")
        return
    video_future = task_info.get('video_future')
    if video_future and not video_future.done():
        video_future.set_result(None)
        await callback_query.answer("⏭ Skipping video mux.")
        await safe_edit_message(task_info.get('status_message'), "⏭ Video mux skipped. Continuing...", reply_markup=None)
    else:
        await callback_query.answer("❌ Already handled or expired.")


@app.on_callback_query(filters.regex(r"^smxt_(\d+)_(\d+)$"))
async def smux_toggle_callback(client, callback_query: CallbackQuery):
    """Toggles an audio track selection for /smux multi-select."""
    task_id = int(callback_query.matches[0].group(1))
    track_index = int(callback_query.matches[0].group(2))

    task_info = active_tasks.get(task_id)
    if not task_info or task_info.get('status') != 'waiting_audio_select':
        await callback_query.answer("❌ Task not found or not in selection mode.")
        return

    if not can_manage_task(task_info, callback_query.from_user.id):
        await callback_query.answer("❌ You can only use controls on your own tasks. Admins can manage any task.")
        return

    selected = task_info.get('selected_indices', set())
    if track_index in selected:
        selected.discard(track_index)
        await callback_query.answer(f"⬜ Deselected track {track_index}")
    else:
        selected.add(track_index)
        await callback_query.answer(f"✅ Selected track {track_index}")
    task_info['selected_indices'] = selected

    # Rebuild and update the message with new toggle states
    source_tracks = task_info.get('source_tracks', [])
    text, keyboard = build_track_selection_ui(source_tracks, selected, task_id)

    # Re-append existing audio info
    renamed_file = task_info.get('renamed_file')
    if renamed_file:
        target_audio = probe_audio_tracks(renamed_file)
        if target_audio:
            text += "\n📁 **Existing audio in downloaded video:**\n"
            for i, t in enumerate(target_audio):
                text += f"  • {t['language'].upper()} — {t['title'] or t['codec']} ({t.get('codec','').upper()})\n"

    # Use the select_msg stored in task, or fall back to callback_query.message
    select_msg = task_info.get('select_msg', callback_query.message)
    await safe_edit_message(select_msg, text, reply_markup=keyboard)


@app.on_callback_query(filters.regex(r"^smxd_(\d+)$"))
async def smux_done_callback(client, callback_query: CallbackQuery):
    """Confirms audio track selection and proceeds with muxing."""
    task_id = int(callback_query.matches[0].group(1))

    task_info = active_tasks.get(task_id)
    if not task_info or task_info.get('status') != 'waiting_audio_select':
        await callback_query.answer("❌ Task not found or not in selection mode.")
        return

    if not can_manage_task(task_info, callback_query.from_user.id):
        await callback_query.answer("❌ You can only use controls on your own tasks. Admins can manage any task.")
        return

    selected_indices = task_info.get('selected_indices', set())
    source_tracks = task_info.get('source_tracks', [])

    # Build list of selected track dicts
    final_selected = [t for t in source_tracks if t['index'] in selected_indices]

    audio_future = task_info.get('audio_future')
    if audio_future and not audio_future.done():
        audio_future.set_result(final_selected)
        if final_selected:
            langs = ', '.join(t['language'].upper() for t in final_selected)
            await callback_query.answer(f"✅ Proceeding with: {langs}")
        else:
            await callback_query.answer("⚠️ No tracks selected, proceeding without audio mux.")
    else:
        await callback_query.answer("❌ Selection already completed or expired.")


@app.on_callback_query(filters.regex(r"^smxl_(\d+)_(.+)$"))
async def smux_lang_callback(client, callback_query: CallbackQuery):
    """Handles language selection for raw audio files in /smux."""
    task_id = int(callback_query.matches[0].group(1))
    selected_lang = callback_query.matches[0].group(2)

    task_info = active_tasks.get(task_id)
    if not task_info or task_info.get('status') != 'waiting_lang_select':
        await callback_query.answer("❌ Task not found or not waiting for language.")
        return

    if not can_manage_task(task_info, callback_query.from_user.id):
        await callback_query.answer("❌ You can only use controls on your own tasks. Admins can manage any task.")
        return

    lang_future = task_info.get('lang_future')
    if lang_future and not lang_future.done():
        lang_future.set_result(selected_lang)
        await callback_query.answer(f"✅ Language: {selected_lang.upper()}")
    else:
        await callback_query.answer("❌ Selection already made or expired.")


@app.on_callback_query(filters.regex(r"^cancel_(\d+)$"))
async def cancel_task_callback(client, callback_query: CallbackQuery):
    """Handles the cancellation of a task via an inline button."""
    task_id = int(callback_query.matches[0].group(1))
    task_info = active_tasks.get(task_id)

    if not task_info:
        await callback_query.answer("❌ Task not found or already completed.")
        return

    if not can_manage_task(task_info, callback_query.from_user.id):
        await callback_query.answer("❌ You can only cancel your own tasks. Admins can cancel any task.")
        return

    status = task_info.get('status')
    if status == 'queued':
        task_info['status'] = 'cancelled'
        await callback_query.answer(f"✅ Task `{task_id}` has been marked for cancellation.")
        await safe_edit_message(task_info['message'], f"✅ Task `{task_id}` was already cancelled and will be skipped.", reply_markup=None)
    elif status == 'downloading':
        process = task_info.get('process')
        if process and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except asyncio.TimeoutError:
                process.kill()
                logging.warning(f"Process for task `{task_id}` did not terminate gracefully, force killing.")
        await callback_query.answer(f"⚠️ Terminating download for task `{task_id}`...")
    elif status == 'uploading':
        task_info['status'] = 'cancelled'
        await callback_query.answer(f"⚠️ Terminating upload for task `{task_id}`...")
    else:
        await callback_query.answer(f"❌ Task `{task_id}` cannot be cancelled as it is currently in state: `{status}`.")


@app.on_callback_query(filters.regex(r"^(menu_|help_)"))
async def menu_callback_handler(client, callback_query: CallbackQuery):
    """Handles button navigation for /start and /help menus."""
    data = callback_query.data

    # Main menu buttons from /start
    if data == "menu_cr":
        text = (
            "📥 **Crunchyroll Download**\n\n"
            "**Usage:** `/anidl [series_id] [options]`\n\n"
            "**Example:**\n"
            "`/anidl GRDQNQ9VR -e 1-12`\n\n"
            "**Common Options:**\n"
            "`-e 1-12` - Download episodes 1 through 12\n"
            "`-e 5` - Download one episode\n"
            "`-e 1,3,5` - Download selected episodes\n"
            "`-e S1-4` - Download specials S1 through S4\n"
            "`--all` - Download every episode\n"
            "`--but 5-8` - Download all except episodes 5 through 8\n"
            "`-q 0` - Best available quality\n"
            "`--dubLang jpn eng hin` - Request Japanese, English and Hindi audio\n"
            "`--dlsubs all` - Request all available subtitle languages\n\n"
            "**Language policy:** Hindi is requested only for Crunchyroll; tracks are downloaded only when available.\n\n"
            "**Get Series ID:** Copy it from the Crunchyroll URL after `/series/`."
        )
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="help_back")]])
        await callback_query.edit_message_text(text, reply_markup=keyboard)

    elif data == "menu_hd":
        text = (
            "📥 **HIDIVE Download**\n\n"
            "**Usage:** `/hidive [series_id] [options]`\n\n"
            "**Example:**\n"
            "`/hidive 12345 -e 1-6`\n\n"
            "**Common Options:**\n"
            "`-e 1-6` - Download episodes 1 through 6\n"
            "`-e 1,3,5` - Download selected episodes\n"
            "`-e S1-4` - Download specials S1 through S4\n"
            "`--all` - Download every episode\n"
            "`--but 5-8` - Download all except episodes 5 through 8\n"
            "`-s 2` - Select season 2\n"
            "`--dubLang jpn eng` - Request Japanese and English audio\n"
            "`--dlsubs all` - Request all available subtitle languages\n\n"
            "**Language policy:** HIDIVE Hindi is not requested.\n\n"
            "**Get Series ID:** Copy it from the HIDIVE URL."
        )
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="help_back")]])
        await callback_query.edit_message_text(text, reply_markup=keyboard)

    elif data == "menu_sign":
        text = (
            "✍️ **Sign Subtitles**\n\n"
            "**Command:** `/sign [series_id] [options]`\n\n"
            "**Example:**\n"
            "`/sign GRDQNQ9VR -e 1 --ontop`\n\n"
            "• Extracts and burns in only sign/song subtitles.\n"
            "• Adds the `--ontop` flag optionally if you want to include 'On Top' styles.\n"
            "• Automatically disables 'On Top' if the title uses 'Sign' actor names."
        )
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="help_back")]])
        await callback_query.edit_message_text(text, reply_markup=keyboard)

    elif data == "menu_mux":
        text = (
            "🎧 **Audio Muxing (smux / animux)**\n\n"
            "**Commands:**\n"
            "• `/smux [id] [options]` - Sign subtitles + audio mux\n"
            "• `/animux [id] [options]` - Normal download + audio mux\n\n"
            "**How it works:**\n"
            "1. Bot downloads and formats the anime video.\n"
            "2. Bot requests you to send the custom audio file.\n"
            "3. You choose tracks or specify language, and the bot muxes it in!\n\n"
            "🎬 **Video Muxing (`--vmux`)**\n"
            "Add `--vmux` to any download command. After the download, send your own video file "
            "and the bot replaces the video track, keeping audio, subs and chapters.\n"
            "Add `--novids` to skip downloading Crunchyroll's video entirely.\n"
            "Example: `/anidl GRDQNQ9VR -e 1 --novids --vmux`"
        )
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="help_back")]])
        await callback_query.edit_message_text(text, reply_markup=keyboard)

    elif data == "menu_queue":
        # Show queue status (same as /queue command)
        if not active_tasks:
            queue_text = "✅ The download queue is empty."
        else:
            queue_text = "📋 **Download Queue Status**\n\n"
            for task_id, task_data in active_tasks.items():
                status = task_data.get('status', 'Unknown')
                user = task_data['message'].from_user.first_name
                if status == 'queued':
                    queue_text += f"🆔 `{task_id}` - **Queued** (Requested by {user})\n"
                elif status == 'downloading':
                    queue_text += f"🆔 `{task_id}` - **Downloading...** (Requested by {user})\n"
                elif status == 'uploading':
                    queue_text += f"🆔 `{task_id}` - **Uploading...** (Requested by {user})\n"
                elif status == 'cancelled':
                    queue_text += f"🆔 `{task_id}` - **Cancelled** (Requested by {user})\n"

        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="help_back")]])
        await callback_query.edit_message_text(queue_text, reply_markup=keyboard)

    elif data == "menu_help":
        # Show help message
        help_text = (
            "❓ **Help - Command Reference**\n\n"
            "📥 **Download Commands**\n"
            "`/anidl [id]` - Download from Crunchyroll\n"
            "`/hidive [id]` - Download from HIDIVE\n"
            "`/sign [id]` - Download with sign subtitles only\n"
            "`/sign [id] --ontop` - Include 'On Top' style matching\n"
            "`/smux [id]` - Download with sign subs + audio muxing\n"
            "`/animux [id]` - Download + audio mux (no sign subs)\n"
            "`--vmux` - Add to any command to mux in your own video file after download\n\n"
            "📋 **Queue Management**\n"
            "`/queue` - View download queue\n"
            "`/cancel [task_id]` - Cancel a task by ID\n"
            "`/cancelall` - Cancel all your queued and active tasks\n"
            "`/auto` - Manage automatic episode and dub monitoring\n"
            "`/auto add cr SERIES_ID` - Monitor a Crunchyroll show\n"
            "`/auto add hd SERIES_ID` - Monitor a HIDIVE show\n"
            "`/auto list` / `/auto remove ID` / `/auto check` - Manage subscriptions\n\n"
            "🛠 **Admin Maintenance**\n"
            "`/gitpull` - Safely fast-forward the configured Git branch\n"
            "`/bash env list|get|set` - Restricted .env editor\n"
            "`/upload widevine` / `/upload playready` - Upload assets to their folders\n\n"
            "📊 **Information**\n"
            "`/stats` - View download statistics\n\n"
            "👤 **Admin Only**\n"
            "`/permit [user_id]` - Add user to allowed list\n"
            "`/unpermit [user_id]` - Remove user from list\n"
            "`/broadcast [msg]` - Send announcement to all users"
        )
        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("📥 CR", callback_data="help_cr"),
                InlineKeyboardButton("📥 HD", callback_data="help_hd")
            ],
            [
                InlineKeyboardButton("✍️ Sign", callback_data="help_sign"),
                InlineKeyboardButton("🎧 Mux", callback_data="help_mux")
            ],
            [
                InlineKeyboardButton("🔙 Back", callback_data="help_back")
            ]
        ])
        await callback_query.edit_message_text(help_text, reply_markup=keyboard)

    # Help navigation buttons
    elif data == "help_cr":
        text = (
            "📥 **Crunchyroll Download**\n\n"
            "**Usage:** `/anidl [series_id] [options]`\n\n"
            "**Example:**\n"
            "`/anidl GRDQNQ9VR -e 1-12`\n\n"
            "**Common Options:**\n"
            "`-e 1-12` - Download episodes 1 through 12\n"
            "`-e 5` - Download one episode\n"
            "`-e 1,3,5` - Download selected episodes\n"
            "`-e S1-4` - Download specials S1 through S4\n"
            "`--all` - Download every episode\n"
            "`--but 5-8` - Download all except episodes 5 through 8\n"
            "`-q 0` - Best available quality\n"
            "`--dubLang jpn eng hin` - Request Japanese, English and Hindi audio\n"
            "`--dlsubs all` - Request all available subtitle languages\n\n"
            "**Language policy:** Hindi is requested only for Crunchyroll; tracks are downloaded only when available.\n\n"
            "**Get Series ID:**\n"
            "Copy from Crunchyroll URL after `/series/`"
        )
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="menu_help")]])
        await callback_query.edit_message_text(text, reply_markup=keyboard)

    elif data == "help_hd":
        text = (
            "📥 **HIDIVE Download**\n\n"
            "**Usage:** `/hidive [series_id] [options]`\n\n"
            "**Example:**\n"
            "`/hidive 12345 -e 1-6`\n\n"
            "**Common Options:**\n"
            "`-e 1-6` - Download episodes 1 through 6\n"
            "`-e 1,3,5` - Download selected episodes\n"
            "`-e S1-4` - Download specials S1 through S4\n"
            "`--all` - Download every episode\n"
            "`--but 5-8` - Download all except episodes 5 through 8\n"
            "`-s 2` - Season number\n"
            "`--dubLang jpn eng` - Request Japanese and English audio\n"
            "`--dlsubs all` - Request all available subtitle languages\n\n"
            "**Language policy:** HIDIVE Hindi is not requested.\n\n"
            "**Get Series ID:**\n"
            "Copy from HIDIVE URL"
        )
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="menu_help")]])
        await callback_query.edit_message_text(text, reply_markup=keyboard)

    elif data == "help_sign":
        text = (
            "✍️ **Sign Subtitle Download**\n\n"
            "**Usage:** `/sign [series_id] [options]`\n"
            "**Usage with On Top:** `/sign [series_id] --ontop [options]`\n\n"
            "**Example:**\n"
            "`/sign GRDQNQ9VR -e 1`\n\n"
            "• Extracts and burns in ONLY song and sign subtitles, ignoring main dialogue.\n"
            "• Use the `--ontop` flag if the title contains sign/song lines marked with 'On Top' style.\n"
            "• If the file uses 'Sign' as an actor name in the subtitle, 'On Top' is automatically disabled to avoid mismatching."
        )
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="menu_help")]])
        await callback_query.edit_message_text(text, reply_markup=keyboard)

    elif data == "help_mux":
        text = (
            "🎧 **Audio Muxing Help**\n\n"
            "**Commands:**\n"
            "• `/smux [series_id] [options]` - Download with sign subs + audio muxing.\n"
            "• `/animux [series_id] [options]` - Download normally + audio muxing (no sign subs).\n\n"
            "**How to Mux:**\n"
            "1. Run the command. Once download is complete, the bot will ask for an audio file.\n"
            "2. Send your custom audio file (.mkv, .mp4, .mka, .aac, .m4s, .mp3, etc.).\n"
            "3. Toggle the tracks you want to keep using the inline buttons.\n"
            "4. Click **Done — Proceed** to mux them together.\n\n"
            "🎬 **Video Muxing (`--vmux`)**\n"
            "• Works with any command: `/anidl`, `/hidive`, `/sign`, `/smux`, `/animux`.\n"
            "• After the download, send your video file (.mkv, .mp4, .ts, .hevc, etc., up to 2 GB).\n"
            "• Only the video track is taken from your file; audio, subs, fonts and chapters stay from the download.\n"
            "• Add `--novids` to skip downloading the video from the service.\n"
            "• Example: `/smux GRDQNQ9VR -e 1 --novids --vmux`\n"
            "• Tap **Skip** if you change your mind."
        )
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="menu_help")]])
        await callback_query.edit_message_text(text, reply_markup=keyboard)

    elif data == "help_back":
        # Return to /start welcome message
        welcome_text = (
            "🎬 **Welcome to ANILA!**\n\n"
            "Your advanced anime download assistant for Crunchyroll and HIDIVE.\n\n"
            "📥 **Download Commands:**\n"
            "• `/anidl` - Crunchyroll download\n"
            "• `/hidive` - HIDIVE download\n"
            "• `/sign` - Sign subtitles only\n"
            "• `/smux` - Sign subs + audio muxing\n"
            "• `/animux` - Normal download + audio muxing\n\n"
            "🤖 Tap below to see quick help or manage the queue."
        )
        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("📥 Crunchyroll", callback_data="menu_cr"),
                InlineKeyboardButton("📥 HIDIVE", callback_data="menu_hd")
            ],
            [
                InlineKeyboardButton("✍️ Sign Subs", callback_data="menu_sign"),
                InlineKeyboardButton("🎧 Audio Mux", callback_data="menu_mux")
            ],
            [
                InlineKeyboardButton("📋 Queue", callback_data="menu_queue"),
                InlineKeyboardButton("❓ Help", callback_data="menu_help")
            ]
        ])
        await callback_query.edit_message_text(welcome_text, reply_markup=keyboard)

    await callback_query.answer()


@app.on_message(filters.command("cancel"))
async def cancel_task(client, message):
    """Cancels a queued or active download task by ID."""
    if not is_permitted(message.from_user.id):
        await message.reply_text("❌ You are not authorized to use this bot.")
        return

    if len(message.command) < 2:
        await message.reply_text("Usage: /cancel [task_id].")
        return

    try:
        task_id = int(message.command[1])
        task_info = active_tasks.get(task_id)

        if not task_info:
            await message.reply_text(f"❌ Task `{task_id}` not found or already completed.")
            return
        if not can_manage_task(task_info, message.from_user.id):
            await message.reply_text("❌ You can only cancel your own tasks. Admins can cancel any task.")
            return

        status = task_info.get('status')
        if status == 'queued':
            task_info['status'] = 'cancelled'
            await message.reply_text(f"✅ Task `{task_id}` has been marked for cancellation.")
        elif status == 'downloading':
            process = task_info.get('process')
            if process and process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=5)
                except asyncio.TimeoutError:
                    process.kill()
                    logging.warning(f"Process for task `{task_id}` did not terminate gracefully, force killing.")
                await message.reply_text(f"⚠️ **Terminating active download for task `{task_id}`.** It may take a moment to stop.")
        elif status == 'uploading':
            task_info['status'] = 'cancelled'
            await message.reply_text(f"⚠️ **Terminating active upload for task `{task_id}`.** It will be cleaned up shortly.")
        else:
            await message.reply_text(f"❌ Task `{task_id}` cannot be cancelled as it is currently in state: `{status}`.")

    except ValueError:
        await message.reply_text("❌ Invalid task ID. Please provide a number.")
    except Exception as e:
        logging.error(f"Error canceling task: {e}")
        await message.reply_text(f"❌ An unexpected error occurred while trying to cancel the task: {e}")

@app.on_message(filters.command("cancelall"))
async def cancel_all_tasks(client, message):
    """Cancel every queued or active task the caller is allowed to manage."""
    if not is_permitted(message.from_user.id):
        await message.reply_text("❌ You are not authorized to use this bot.")
        return

    cancelled_queued = 0
    cancelled_active = 0

    for task_id, task_info in list(active_tasks.items()):
        if not can_manage_task(task_info, message.from_user.id):
            continue
        status = task_info.get("status", "Unknown")
        if status in ("cancelled", "completed", "failed"):
            continue
        if status == "queued":
            task_info["status"] = "cancelled"
            cancelled_queued += 1
            continue

        # Mark first so upload callbacks and other task stages can observe cancellation.
        task_info["status"] = "cancelled"
        process = task_info.get("process")
        if process and process.returncode is None:
            try:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=5)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
            except ProcessLookupError:
                pass
            except Exception as e:
                logging.warning("Could not stop process for task %s: %s", task_id, e)
        cancelled_active += 1

    total = cancelled_queued + cancelled_active
    if total:
        await message.reply_text(
            "🛑 **Cancel All**\n\n"
            f"✅ Queued tasks cancelled: {cancelled_queued}\n"
            f"⚠️ Active tasks marked/stopped: {cancelled_active}\n\n"
            "Active uploads may take a moment to stop."
        )
    else:
        await message.reply_text("✅ No cancellable tasks found for your account.")

@app.on_message(filters.command("queue"))
async def list_queue(client, message):
    """Lists the current status of the download queue and active tasks."""
    if not is_permitted(message.from_user.id):
        await message.reply_text("❌ You are not authorized to use this bot.")
        return

    if not active_tasks:
        await message.reply_text("✅ The download queue is empty.")
        return

    queue_info = "📋 **Download Queue Status**\n\n"
    for task_id, task_data in active_tasks.items():
        status = task_data.get('status', 'Unknown')
        user = task_data['message'].from_user.first_name
        
        if status == 'queued':
            queue_info += f"🆔 `{task_id}` - **Queued** (Requested by {user})\n"
        elif status == 'downloading':
            queue_info += f"🆔 `{task_id}` - **Downloading...** (Requested by {user})\n"
        elif status == 'uploading':
            queue_info += f"🆔 `{task_id}` - **Uploading...** (Requested by {user})\n"
        elif status == 'cancelled':
            queue_info += f"🆔 `{task_id}` - **Cancelled** (Requested by {user})\n"
    
    await message.reply_text(queue_info)


@app.on_message(filters.command("stats"))
async def stats_command(client, message):
    """Shows download statistics from MongoDB."""
    if not is_permitted(message.from_user.id):
        await message.reply_text("❌ You are not authorized to use this bot.")
        return

    if not mongo_client:
        await message.reply_text("❌ Statistics unavailable (database not connected)")
        return

    try:
        from datetime import datetime, timezone

        # Get current time info for time-based queries
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_ago = now.timestamp() - (7 * 24 * 60 * 60)

        # Total completed downloads
        total = logs_collection.count_documents({"status": "completed"})

        # Today's downloads (timestamp >= start of today)
        today_count = logs_collection.count_documents({
            "status": "completed",
            "timestamp": {"$gte": today_start.timestamp()}
        })

        # This week's downloads
        week_count = logs_collection.count_documents({
            "status": "completed",
            "timestamp": {"$gte": week_ago}
        })

        # Service breakdown - check file_name patterns
        cr_count = logs_collection.count_documents({
            "status": "completed",
            "$or": [
                {"file_name": {"$regex": "^CR_", "$options": "i"}},
                {"file_name": {"$regex": "\\[CR\\]", "$options": "i"}}
            ]
        })

        hd_count = logs_collection.count_documents({
            "status": "completed",
            "file_name": {"$regex": "^(HD_|.*\\[HD\\])", "$options": "i"}
        })

        # Active users (distinct user_id)
        user_count = len(logs_collection.distinct("user_id", {"status": "completed"}))

        stats_text = (
            "📊 **Bot Statistics**\n\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"📥 **Total Downloads:** {total}\n"
            f"📅 **Today:** {today_count}\n"
            f"📆 **This Week:** {week_count}\n\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🟠 **Crunchyroll:** {cr_count}\n"
            f"🔵 **HIDIVE:** {hd_count}\n\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 **Active Users:** {user_count}"
        )

        await message.reply_text(stats_text)

    except Exception as e:
        logging.error(f"Error fetching statistics: {e}")
        await message.reply_text("❌ Failed to fetch statistics")


@app.on_message(filters.command("broadcast"))
async def broadcast_command(client, message):
    """Sends an announcement to all permitted users. Admin only."""
    # Check if user is owner or admin
    if message.from_user.id not in [OWNER_ID] + ADMIN_IDS:
        await message.reply_text("❌ You do not have permission to use this command.")
        return

    # Get the broadcast message
    if len(message.command) < 2:
        await message.reply_text("Usage: /broadcast [message]")
        return

    broadcast_text = message.text.split(None, 1)[1]  # Get everything after /broadcast

    # Format the announcement
    announcement = f"📢 **Announcement**\n\n{broadcast_text}"

    # Collect all recipients: OWNER_ID + ADMIN_IDS + permitted users
    recipients = set([OWNER_ID] + ADMIN_IDS)
    recipients.update(get_permitted_users())

    # Remove the sender from recipients (don't send to themselves)
    recipients.discard(message.from_user.id)

    success_count = 0
    fail_count = 0

    status_msg = await message.reply_text("📤 Broadcasting...")

    for user_id in recipients:
        try:
            await client.send_message(user_id, announcement)
            success_count += 1
        except Exception as e:
            logging.warning(f"Failed to send broadcast to {user_id}: {e}")
            fail_count += 1

    result_text = (
        "✅ **Broadcast Complete**\n\n"
        f"📤 Sent: {success_count}\n"
        f"❌ Failed: {fail_count}"
    )

    await status_msg.edit_text(result_text)


def get_latest_file(directory: str) -> Optional[str]:
    """Get the most recent file from the specified directory."""
    try:
        files = [os.path.join(directory, f) for f in os.listdir(directory) if f.endswith(".mkv")]
        return max(files, key=os.path.getctime) if files else None
    except Exception as e:
        logging.error(f"Error getting latest file: {e}")
        return None

if __name__ == "__main__":
    logging.info("Bot is running...")
    if not os.path.exists(VIDEO_DIR):
        os.makedirs(VIDEO_DIR)
    if not os.path.exists(LOGS_DIR):
        os.makedirs(LOGS_DIR)
    app.run()
