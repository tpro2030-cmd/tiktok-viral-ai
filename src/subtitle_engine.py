"""Dynamic TikTok-style ASS subtitles generated via faster-whisper word timestamps."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from src.config import (
    TARGET_HEIGHT,
    TARGET_WIDTH,
    WHISPER_COMPUTE_TYPE,
    WHISPER_DEVICE,
    WHISPER_MODEL,
)

logger = logging.getLogger(__name__)

# IMPORTANT: ASS uses BGR hex byte order! RGB #FFD700 -> BGR &H0000D7FF, #00FFFF -> BGR &H00FFFF00
ASS_COLOR_WHITE = "&H00FFFFFF"
ASS_COLOR_ACTIVE_YELLOW = "&H0000D7FF"
ASS_COLOR_ACTIVE_CYAN = "&H00FFFF00"
ASS_COLOR_BLACK = "&H00000000"

_cached_whisper_model = None


@dataclass
class WordTiming:
    """Single transcribed word with start and end timestamps in seconds."""

    text: str
    start: float
    end: float


def _get_whisper_model():
    """Lazily initialize and cache the faster-whisper CPU int8 model."""
    global _cached_whisper_model
    if _cached_whisper_model is None:
        from faster_whisper import WhisperModel

        logger.info(
            "Chargement du modèle faster-whisper (%s, device=%s, compute_type=%s)...",
            WHISPER_MODEL,
            WHISPER_DEVICE,
            WHISPER_COMPUTE_TYPE,
        )
        _cached_whisper_model = WhisperModel(
            WHISPER_MODEL,
            device=WHISPER_DEVICE,
            compute_type=WHISPER_COMPUTE_TYPE,
        )
    return _cached_whisper_model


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
    max_words: int = 2,
    max_chars: int = 14,
    max_gap_sec: float = 0.30,
) -> list[list[WordTiming]]:
    """Group word timings into high-impact 1-2 word TikTok subtitle bursts."""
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
    """Render bold centered ASS subtitles (1-2 words) alternating yellow/cyan with pop effect."""
    header = f"""[Script Info]
Title: TikTok Viral AI Subtitles
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: {TARGET_WIDTH}
PlayResY: {TARGET_HEIGHT}

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: TikTok,Montserrat Black,92,{ASS_COLOR_WHITE},{ASS_COLOR_ACTIVE_YELLOW},{ASS_COLOR_BLACK},&H80000000,-1,0,0,0,100,100,1,0,1,8,5,5,50,50,50,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    chunks = group_words_into_chunks(words)
    events: list[str] = []
    last_end = 0.0
    spoken_word_idx = 0

    for chunk in chunks:
        chunk_end = chunk[-1].end
        for idx, active_word in enumerate(chunk):
            start = max(active_word.start, last_end)
            if idx + 1 < len(chunk):
                end = max(chunk[idx + 1].start, start + 0.08)
            else:
                end = max(chunk_end, start + 0.12)
            # Keep monotonic non-overlapping dialogue lines
            if end <= start:
                end = start + 0.08
            last_end = end

            active_color = (
                ASS_COLOR_ACTIVE_YELLOW if spoken_word_idx % 2 == 0 else ASS_COLOR_ACTIVE_CYAN
            )
            spoken_word_idx += 1

            rendered_parts: list[str] = []
            for j, w in enumerate(chunk):
                safe = escape_ass_text(w.text).upper()
                if not safe:
                    continue
                if j == idx:
                    rendered_parts.append(
                        f"{{\\c{active_color}&\\t(0,60,\\fscx118\\fscy118)\\t(60,130,\\fscx100\\fscy100)}}{safe}{{\\r}}"
                    )
                else:
                    rendered_parts.append(safe)

            line_text = " ".join(rendered_parts)
            events.append(
                f"Dialogue: 0,{format_ass_timestamp(start)},{format_ass_timestamp(end)},TikTok,,0,0,0,,{line_text}"
            )

    return header + "\n".join(events) + "\n"


def generate_ass_subtitles(audio_path: Path, output_ass_path: Path) -> Path:
    """Transcribe French audio with faster-whisper and write styled TikTok .ass subtitles."""
    output_ass_path.parent.mkdir(parents=True, exist_ok=True)
    model = _get_whisper_model()

    logger.info("Transcription faster-whisper (word_timestamps=True) : %s", audio_path.name)
    segments, _info = model.transcribe(
        str(audio_path),
        language="fr",
        word_timestamps=True,
        vad_filter=True,
        beam_size=5,
    )

    words: list[WordTiming] = []
    for segment in segments:
        if segment.words:
            for w in segment.words:
                txt = (w.word or "").strip()
                if txt:
                    words.append(WordTiming(text=txt, start=float(w.start), end=float(w.end)))
        else:
            # Fallback if a segment lacks word-level timestamps
            tokens = (segment.text or "").strip().split()
            if not tokens:
                continue
            seg_dur = max(0.2, float(segment.end) - float(segment.start))
            step = seg_dur / len(tokens)
            for idx, tok in enumerate(tokens):
                w_start = float(segment.start) + idx * step
                words.append(WordTiming(text=tok, start=w_start, end=w_start + step))

    if not words:
        raise RuntimeError("faster-whisper n'a détecté aucun mot dans la piste audio.")

    ass_content = _build_ass_content(words)
    output_ass_path.write_text(ass_content, encoding="utf-8")
    logger.info("Sous-titres .ass générés : %s (%d mots)", output_ass_path.name, len(words))
    return output_ass_path
