"""Central configuration for Velox — Automated TikTok Video Pipeline."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# Branding
CHANNEL_NAME: str = "Velox"

# Directories
BASE_DIR: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = BASE_DIR / "data"
HISTORY_FILE: Path = DATA_DIR / "history.json"
ANALYTICS_FILE: Path = DATA_DIR / "analytics.json"
ASSETS_DIR: Path = BASE_DIR / "assets"
FONTS_DIR: Path = ASSETS_DIR / "fonts"
OUTPUT_DIR: Path = BASE_DIR / "output"
WORK_DIR: Path = BASE_DIR / "work"
STORIES_DIR: Path = BASE_DIR / "docs" / "stories"
PENDING_STORY_FILE: Path = OUTPUT_DIR / "pending_story_push.json"

# Secrets / API keys
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
YOUTUBE_API_KEY: str = os.getenv("YOUTUBE_API_KEY", "").strip()
COVERR_API_KEY: str = os.getenv("COVERR_API_KEY", "").strip()
PEXELS_API_KEY: str = os.getenv("PEXELS_API_KEY", "").strip()
PIXABAY_API_KEY: str = os.getenv("PIXABAY_API_KEY", "").strip()
POLLINATIONS_API_KEY: str = os.getenv("POLLINATIONS_API_KEY", "").strip()
POLLINATIONS_FREE_INTERVAL_SEC: float = 46.0
TIKTOK_CLIENT_KEY: str = os.getenv("TIKTOK_CLIENT_KEY", "").strip()
TIKTOK_CLIENT_SECRET: str = os.getenv("TIKTOK_CLIENT_SECRET", "").strip()
TIKTOK_ACCESS_TOKEN: str = os.getenv("TIKTOK_ACCESS_TOKEN", "").strip()
TIKTOK_REFRESH_TOKEN: str = os.getenv("TIKTOK_REFRESH_TOKEN", "").strip()
TIKTOK_PRIVACY_LEVEL: str = os.getenv("TIKTOK_PRIVACY_LEVEL", "SELF_ONLY").strip() or "SELF_ONLY"
GH_SECRETS_TOKEN: str = os.getenv("GH_SECRETS_TOKEN", "").strip()
NTFY_TOPIC: str = os.getenv("NTFY_TOPIC", "").strip()
NTFY_SERVER: str = os.getenv("NTFY_SERVER", "https://ntfy.sh").strip().rstrip("/") or "https://ntfy.sh"

# Models & pipeline count
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
try:
    VIDEO_COUNT: int = max(1, int(os.getenv("VIDEO_COUNT", "1")))
except ValueError:
    VIDEO_COUNT = 1

# Video & audio targets (Velox 61-65s TikTok Creator Rewards monetizable format)
TARGET_WIDTH: int = 1080
TARGET_HEIGHT: int = 1920
POLLINATIONS_HEIGHT: int = 2120
TARGET_FPS: int = 30
MIN_DURATION_SEC: float = 60.5
TARGET_MIN_DURATION_SEC: float = 61.0
TARGET_MAX_DURATION_SEC: float = 65.0
MAX_DURATION_SEC: float = 72.0
VIDEO_FORMAT: str = os.getenv("VIDEO_FORMAT", "auto").strip().lower() or "auto"

DURATION_PROFILES: dict[str, dict[str, float | int | str]] = {
    "short": {
        "label": "Format court (35-42 s)",
        "min_duration_sec": 33.0,
        "target_min_duration_sec": 35.0,
        "target_max_duration_sec": 42.0,
        "soft_max_warn_sec": 43.5,
        "max_duration_sec": 48.0,
        "tts_target_sec": 38.0,
        "tts_min_pacing_sec": 34.8,
        "tts_max_pacing_sec": 41.5,
        "expand_trigger_sec": 34.0,
        "trim_trigger_sec": 43.0,
        "min_words": 95,
        "max_words": 115,
        "ideal_words": 105,
        "word_floor": 88,
        "word_ceiling": 124,
        "min_scenes": 10,
        "max_scenes": 12,
        "words_per_scene": "8 à 11",
        "sec_per_scene": "3 à 4",
        "twist_window": "~18–20 s, Scènes 5–6",
    },
    "long": {
        "label": "Dossier complet monétisable (61-65 s)",
        "min_duration_sec": 60.5,
        "target_min_duration_sec": 61.0,
        "target_max_duration_sec": 65.0,
        "soft_max_warn_sec": 65.5,
        "max_duration_sec": 72.0,
        "tts_target_sec": 62.5,
        "tts_min_pacing_sec": 60.8,
        "tts_max_pacing_sec": 64.5,
        "expand_trigger_sec": 60.5,
        "trim_trigger_sec": 65.5,
        "min_words": 165,
        "max_words": 180,
        "ideal_words": 172,
        "word_floor": 158,
        "word_ceiling": 188,
        "min_scenes": 14,
        "max_scenes": 16,
        "words_per_scene": "10 à 13",
        "sec_per_scene": "environ 4",
        "twist_window": "~30–35 s, Scènes 7–8",
    },
}


def resolve_video_format(mode: str | None = None, utc_hour: int | None = None) -> str:
    """Resolve 'short' or 'long' format (auto = 2 short daytime + 1 long evening prime-time)."""
    raw = (VIDEO_FORMAT if mode is None else mode).strip().lower()
    if raw in ("short", "long"):
        return raw
    hour = datetime.now(timezone.utc).hour if utc_hour is None else int(utc_hour)
    return "long" if 18 <= hour <= 23 else "short"
AUDIO_LUFS_TARGET: float = -14.0
AUDIO_TRUE_PEAK: float = -1.5
AUDIO_LRA_TARGET: float = 11.0
TAIL_PAD_SEC: float = 0.5
BGM_VOLUME: float = 0.14
SFX_VOLUME: float = 0.24

# Text-to-Speech (edge-tts with native WordBoundary timestamps)
TTS_VOICE: str = os.getenv("TTS_VOICE", "fr-FR-HenriNeural").strip() or "fr-FR-HenriNeural"
TTS_FALLBACK_VOICE: str = os.getenv("TTS_FALLBACK_VOICE", "fr-FR-DeniseNeural").strip() or "fr-FR-DeniseNeural"
TTS_TERTIARY_VOICE: str = "fr-FR-RemyMultilingualNeural"
TTS_RATE: str = os.getenv("TTS_RATE", "+5%").strip() or "+5%"
TTS_PITCH: str = os.getenv("TTS_PITCH", "+2Hz").strip() or "+2Hz"

# HTTP headers (required by Wikipedia REST API & Wikimedia Commons)
HTTP_HEADERS: dict[str, str] = {
    "User-Agent": "VeloxTikTokBot/2.0 (https://github.com/tpro2030-cmd/tiktok-viral-ai; Automated Content Pipeline)"
}
