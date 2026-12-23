"""Dynamic Montserrat-Black ASS subtitles synchronized with Edge-TTS word timestamps."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from src.config import TARGET_HEIGHT, TARGET_WIDTH

logger = logging.getLogger(__name__)

# IMPORTANT: ASS uses BGR hex byte order! RGB #FFD700 -> BGR &H0000D7FF
ASS_COLOR_WHITE = "&H00FFFFFF"
ASS_COLOR_ACTIVE_YELLOW = "&H0000D7FF"
ASS_COLOR_BLACK = "&H00000000"


@dataclass
class WordTiming:
    """Single spoken word with start and end timestamps in seconds."""

    text: str
    start: float
    end: float


def format_ass_timestamp(seconds: float) -> str:
    """Format seconds as ASS timestamp H:MM:SS.cc."""
    clamped = max(0.0, seconds)
    total_cs = int(round(clamped * 100))
    cs = total_cs % 100
    total_sec = total_cs // 100
    sec = total_sec % 60
    total_min = total_sec // 60
    minutes = total_min % 60
    hours = total_min // 60
    return f"{hours}:{minutes:02d}:{sec:02d}.{cs:02d}"


def escape_ass_text(text: str) -> str:
    """Escape characters that carry special meaning inside ASS override tags."""
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}").replace("\n", " ").strip()


def group_words_into_chunks(
    words: Sequence[WordTiming],
    max_words: int = 3,
    max_chars: int = 18,
    max_gap_sec: float = 0.35,
) -> list[list[WordTiming]]:
    """Group word timings into crisp 2-3 word viral TikTok subtitle chunks."""
    chunks: list[list[WordTiming]] = []
    current: list[WordTiming] = []
    current_len = 0

    for word in words:
        w_text = word.text.strip()
        if not w_text:
            continue
        if current:
            gap = word.start - current[-1].end
            prev_ends_pause = current[-1].text.strip().endswith((".", "!", "?", "…", ",", ":", ";"))
            projected_len = current_len + 1 + len(w_text)
            if (
                len(current) >= max_words
                or projected_len > max_chars
                or gap > max_gap_sec
                or prev_ends_pause
            ):
                chunks.append(current)
                current = []
                current_len = 0

        current.append(WordTiming(text=w_text, start=word.start, end=word.end))
        current_len = len(w_text) if current_len == 0 else current_len + 1 + len(w_text)

    if current:
        chunks.append(current)
    return chunks


def _build_ass_content(words: Sequence[WordTiming]) -> str:
    """Render Montserrat-Black ASS subtitles (yellow/white highlight) in TikTok safe zone."""
    header = f"""[Script Info]
Title: Velox TikTok Subtitles
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: {TARGET_WIDTH}
PlayResY: {TARGET_HEIGHT}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: TikTok,Montserrat Black,82,{ASS_COLOR_WHITE},{ASS_COLOR_ACTIVE_YELLOW},{ASS_COLOR_BLACK},&H80000000,-1,0,0,0,100,100,1,0,1,7,4,2,70,70,480,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    chunks = group_words_into_chunks(words)
    events: list[str] = []
    last_end = 0.0

    for chunk in chunks:
        chunk_end = chunk[-1].end
        for idx, active_word in enumerate(chunk):
            start = max(active_word.start, last_end)
            if idx + 1 < len(chunk):
                end = max(chunk[idx + 1].start, start + 0.06)
            else:
                end = max(chunk_end, start + 0.10)
            if end <= start:
                end = start + 0.06
            last_end = end

            rendered_parts: list[str] = []
            for j, w in enumerate(chunk):
                safe = escape_ass_text(w.text).upper()
                if not safe:
                    continue
                if j == idx:
                    rendered_parts.append(
                        f"{{\\c{ASS_COLOR_ACTIVE_YELLOW}&\\t(0,65,\\fscx114\\fscy114)\\t(65,140,\\fscx100\\fscy100)}}{safe}{{\\r}}"
                    )
                else:
                    rendered_parts.append(safe)

            line_text = " ".join(rendered_parts)
            events.append(
                f"Dialogue: 0,{format_ass_timestamp(start)},{format_ass_timestamp(end)},TikTok,,0,0,0,,{line_text}"
            )

    return header + "\n".join(events) + "\n"


def generate_ass_subtitles(words: Sequence[WordTiming], output_ass_path: Path) -> Path:
    """Write styled TikTok .ass subtitles directly from synchronized Edge-TTS word timings."""
    if not words:
        raise ValueError("Aucun timestamp de mot fourni pour générer les sous-titres .ass.")
    output_ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_content = _build_ass_content(words)
    output_ass_path.write_text(ass_content, encoding="utf-8")
    logger.info("Sous-titres .ass générés : %s (%d mots synchronisés)", output_ass_path.name, len(words))
    return output_ass_path
