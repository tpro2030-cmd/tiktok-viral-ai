"""Central configuration for Velox — Automated TikTok Video Pipeline."""

from __future__ import annotations

import os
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
ASSETS_DIR: Path = BASE_DIR / "assets"
FONTS_DIR: Path = ASSETS_DIR / "fonts"
OUTPUT_DIR: Path = BASE_DIR / "output"
WORK_DIR: Path = BASE_DIR / "work"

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
