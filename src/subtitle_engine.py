"""Dynamic Montserrat-Black ASS subtitles, frame-0 thumbnail title card, and follow CTA banner."""

from __future__ import annotations

import logging
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from src.config import CHANNEL_NAME, TARGET_HEIGHT, TARGET_WIDTH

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


def _build_ass_content(
    words: Sequence[WordTiming],
    cover_title: str = "",
    episode_number: int | None = None,
    total_duration: float | None = None,
    badge_prefix: str = "",
    accent_color_bgr: str = ASS_COLOR_ACTIVE_YELLOW,
) -> str:
    """Render Montserrat-Black ASS subtitles, frame-0 thumbnail title card, and follow CTA banner."""
    accent = (accent_color_bgr or ASS_COLOR_ACTIVE_YELLOW).strip()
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
Style: TikTok,Montserrat Black,82,{ASS_COLOR_WHITE},{accent},{ASS_COLOR_BLACK},&H80000000,-1,0,0,0,100,100,1,0,1,7,4,2,70,70,480,1
Style: HookBadge,Montserrat Black,44,&H00101216,{accent},{accent},{accent},-1,0,0,0,100,100,2,0,3,14,0,8,70,70,275,1
Style: HookTitle,Montserrat Black,86,{ASS_COLOR_WHITE},{accent},{ASS_COLOR_BLACK},&H96000000,-1,0,0,0,100,100,1,0,1,10,6,8,65,65,375,1
Style: FollowCTA,Montserrat Black,48,&H00101216,{accent},{accent},{accent},-1,0,0,0,100,100,2,0,3,16,0,8,70,70,255,1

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
                        f"{{\\c{accent}&\\t(0,65,\\fscx114\\fscy114)\\t(65,140,\\fscx100\\fscy100)}}{safe}{{\\r}}"
                    )
                else:
                    rendered_parts.append(safe)

            line_text = " ".join(rendered_parts)
            events.append(
                f"Dialogue: 0,{format_ass_timestamp(start)},{format_ass_timestamp(end)},TikTok,,0,0,0,,{line_text}"
            )

    # Frame-0 clickable thumbnail card (0.00s -> 1.90s, NO fade-in so Frame 0 is 100% opaque!)
    clean_title = cover_title.strip()
    prefix = (badge_prefix or f"HISTOIRE {CHANNEL_NAME.upper()}").strip().upper()
    if "PARTIE" in prefix or "EPISODE" in prefix:
        badge_text = prefix
    elif episode_number is not None and episode_number > 0:
        badge_text = f"{prefix} #{episode_number}"
    else:
        badge_text = prefix

    if badge_text and (episode_number is not None or clean_title):
        events.append(
            f"Dialogue: 1,0:00:00.00,0:00:01.90,HookBadge,,0,0,0,,{{\\fad(0,250)}}{escape_ass_text(badge_text)}"
        )

    if clean_title:
        wrapped = textwrap.wrap(escape_ass_text(clean_title).upper(), width=16)[:3]
        if len(wrapped) >= 2:
            wrapped[-1] = f"{{\\c{accent}&}}{wrapped[-1]}{{\\r}}"
        title_ass = r"\N".join(wrapped)
        events.append(
            f"Dialogue: 1,0:00:00.00,0:00:01.90,HookTitle,,0,0,0,,{{\\fad(0,250)}}{title_ass}"
        )

    # Visual follow CTA banner during the final 4.8 seconds (pure Latin glyphs for Montserrat-Black)
    end_sec = max(float(total_duration or 0.0), last_end)
    if end_sec >= 8.0:
        cta_start = max(2.2, end_sec - 4.8)
        cta_end = end_sec
        cta_text = f"+ ABONNE-TOI • {CHANNEL_NAME.upper()}"
        events.append(
            f"Dialogue: 1,{format_ass_timestamp(cta_start)},{format_ass_timestamp(cta_end)},FollowCTA,,0,0,0,,"
            f"{{\\fad(180,200)\\t(0,140,\\fscx108\\fscy108)\\t(140,280,\\fscx100\\fscy100)}}{escape_ass_text(cta_text)}"
        )

    return header + "\n".join(events) + "\n"


def generate_ass_subtitles(
    words: Sequence[WordTiming],
    output_ass_path: Path,
    *,
    cover_title: str = "",
    episode_number: int | None = None,
    total_duration: float | None = None,
    badge_prefix: str = "",
    accent_color_bgr: str = ASS_COLOR_ACTIVE_YELLOW,
) -> Path:
    """Write styled TikTok .ass subtitles directly from synchronized Edge-TTS word timings."""
    if not words:
        raise ValueError("Aucun timestamp de mot fourni pour générer les sous-titres .ass.")
    output_ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_content = _build_ass_content(
        words,
        cover_title=cover_title,
        episode_number=episode_number,
        total_duration=total_duration,
        badge_prefix=badge_prefix,
        accent_color_bgr=accent_color_bgr,
    )
    output_ass_path.write_text(ass_content, encoding="utf-8")
    logger.info("Sous-titres .ass générés : %s (%d mots synchronisés)", output_ass_path.name, len(words))
    return output_ass_path
