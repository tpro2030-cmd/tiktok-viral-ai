"""Central configuration for TikTok Viral AI — GitHub Actions Edition."""

from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# Directories
BASE_DIR: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = BASE_DIR / "data"
HISTORY_FILE: Path = DATA_DIR / "history.json"
OUTPUT_DIR: Path = BASE_DIR / "output"
WORK_DIR: Path = BASE_DIR / "work"

# Secrets / API keys
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
YOUTUBE_API_KEY: str = os.getenv("YOUTUBE_API_KEY", "").strip()
TIKTOK_ACCESS_TOKEN: str = os.getenv("TIKTOK_ACCESS_TOKEN", "").strip()

# Models & pipeline count
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
try:
    VIDEO_COUNT: int = max(1, int(os.getenv("VIDEO_COUNT", "2")))
except ValueError:
    VIDEO_COUNT = 2

# Video & audio targets
TARGET_WIDTH: int = 1080
TARGET_HEIGHT: int = 1920
TARGET_FPS: int = 30
MIN_DURATION_SEC: float = 61.0
TARGET_MIN_DURATION_SEC: float = 65.0
TARGET_MAX_DURATION_SEC: float = 85.0
AUDIO_LUFS_TARGET: float = -14.0
AUDIO_TRUE_PEAK: float = -1.5
AUDIO_LRA_TARGET: float = 11.0
TAIL_PAD_SEC: float = 0.6

# Text-to-Speech (edge-tts)
TTS_VOICE: str = "fr-FR-HenriNeural"
TTS_RATE: str = "+8%"

# Subtitles (faster-whisper)
WHISPER_MODEL: str = "small"
WHISPER_DEVICE: str = "cpu"
WHISPER_COMPUTE_TYPE: str = "int8"

# HTTP headers (required by Wikipedia REST API & Wikimedia Commons)
HTTP_HEADERS: dict[str, str] = {
    "User-Agent": "TikTokViralAI/1.0 (https://github.com/; History Automation Bot)"
}
