"""Expressive French voice-over synthesis using edge-tts with native WordBoundary timestamps."""

from __future__ import annotations

import asyncio
import inspect
import logging
import subprocess
import time
from pathlib import Path
from typing import Sequence

import edge_tts

from src.config import (
    TTS_FALLBACK_VOICE,
    TTS_PITCH,
    TTS_RATE,
    TTS_TERTIARY_VOICE,
    TTS_VOICE,
)
from src.scriptwriter import Scene
from src.subtitle_engine import WordTiming

logger = logging.getLogger(__name__)

_EDGE_TTS_TICKS_PER_SEC = 10_000_000.0


def get_media_duration(file_path: Path) -> float:
    """Return exact duration in seconds of an audio/video file via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(file_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return float(result.stdout.strip())


def _split_text_timings(text: str, start_sec: float, end_sec: float) -> list[WordTiming]:
    """Proportionally distribute a time span across whitespace-separated words."""
    tokens = [tok.strip() for tok in text.split() if tok.strip()]
    if not tokens:
        return []
    total_dur = max(0.08 * len(tokens), end_sec - start_sec)
    weights = [max(1, len(tok)) for tok in tokens]
    total_weight = float(sum(weights))

    cursor = max(0.0, start_sec)
    timings: list[WordTiming] = []
    for tok, weight in zip(tokens, weights):
        word_dur = total_dur * (weight / total_weight)
        timings.append(WordTiming(text=tok, start=cursor, end=cursor + word_dur))
        cursor += word_dur
    return timings


def build_word_timings(
    text: str,
    total_duration: float,
    word_events: Sequence[dict] | None = None,
    sentence_events: Sequence[dict] | None = None,
) -> list[WordTiming]:
    """Resolve best available synchronized word timings (WordBoundary > SentenceBoundary > proportional)."""
    if word_events:
        timings: list[WordTiming] = []
        for ev in word_events:
            word_text = str(ev.get("text", "")).strip()
            if not word_text:
                continue
            start = max(0.0, float(ev.get("offset", 0)) / _EDGE_TTS_TICKS_PER_SEC)
            dur = max(0.04, float(ev.get("duration", 0)) / _EDGE_TTS_TICKS_PER_SEC)
            timings.append(WordTiming(text=word_text, start=start, end=start + dur))
        if timings:
            return timings

    if sentence_events:
        timings = []
        for ev in sentence_events:
            s_text = str(ev.get("text", "")).strip()
            if not s_text:
                continue
            start = max(0.0, float(ev.get("offset", 0)) / _EDGE_TTS_TICKS_PER_SEC)
            dur = max(0.15, float(ev.get("duration", 0)) / _EDGE_TTS_TICKS_PER_SEC)
            timings.extend(_split_text_timings(s_text, start, start + dur))
        if timings:
            return timings

    return _split_text_timings(text, 0.0, max(0.5, total_duration))


def _create_communicate(text: str, voice: str, rate: str, pitch: str) -> edge_tts.Communicate:
    kwargs: dict[str, str] = {
        "text": text,
        "voice": voice,
        "rate": rate,
        "pitch": pitch,
    }
    try:
        sig = inspect.signature(edge_tts.Communicate.__init__)
        if "boundary" in sig.parameters:
            kwargs["boundary"] = "WordBoundary"
    except (TypeError, ValueError):
        pass
    return edge_tts.Communicate(**kwargs)


async def _stream_edge_tts(
    text: str,
    output_path: Path,
    voice: str,
    rate: str,
    pitch: str,
) -> tuple[list[dict], list[dict]]:
    communicate = _create_communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    word_events: list[dict] = []
    sentence_events: list[dict] = []

    with output_path.open("wb") as audio_fh:
        async for chunk in communicate.stream():
            chunk_type = chunk.get("type")
            if chunk_type == "audio":
                data = chunk.get("data")
                if data:
                    audio_fh.write(data)
            elif chunk_type == "WordBoundary":
                word_events.append(chunk)
            elif chunk_type == "SentenceBoundary":
                sentence_events.append(chunk)

    return word_events, sentence_events


def _compute_adjusted_rate(current_rate: str, current_duration: float, target_duration: float = 62.5) -> str:
    """Compute a clamped edge-tts rate percentage to land narration near target_duration."""
    try:
        pct = int(str(current_rate).strip().replace("%", "").replace("+", ""))
    except ValueError:
        pct = 0
    current_factor = max(0.5, 1.0 + pct / 100.0)
    needed_factor = current_factor * (current_duration / max(1.0, target_duration))
    min_pct = 8 if pct >= 10 else -10
    new_pct = max(min_pct, min(22, int(round((needed_factor - 1.0) * 100.0))))
    return f"{new_pct:+d}%"


def synthesize_voiceover(
    text: str,
    output_path: Path,
    voice: str = TTS_VOICE,
    fallback_voice: str = TTS_FALLBACK_VOICE,
    rate: str = TTS_RATE,
    pitch: str = TTS_PITCH,
    max_retries: int = 3,
    min_pacing_sec: float = 60.8,
    max_pacing_sec: float = 64.5,
    target_pacing_sec: float = 62.5,
) -> tuple[float, list[WordTiming]]:
    """Generate expressive French MP3 narration and return (duration_sec, word_timings)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cleaned_text = text.strip()
    if not cleaned_text:
        raise ValueError("Le texte de narration est vide.")

    voices_to_try: list[str] = []
    for candidate in (voice, fallback_voice, TTS_TERTIARY_VOICE):
        if candidate and candidate not in voices_to_try:
            voices_to_try.append(candidate)

    last_error: Exception | None = None
    for v_idx, active_voice in enumerate(voices_to_try):
        attempts = max_retries if v_idx == 0 else 2
        for attempt in range(1, attempts + 1):
            try:
                logger.info(
                    "Génération voix off edge-tts (%s, rate=%s, pitch=%s, tentative %d/%d)...",
                    active_voice,
                    rate,
                    pitch,
                    attempt,
                    attempts,
                )
                word_events, sentence_events = asyncio.run(
                    _stream_edge_tts(cleaned_text, output_path, active_voice, rate, pitch)
                )
                if not output_path.exists() or output_path.stat().st_size < 1024:
                    raise RuntimeError("Le fichier audio généré est vide ou invalide.")

                duration = get_media_duration(output_path)
                word_timings = build_word_timings(
                    cleaned_text,
                    duration,
                    word_events=word_events,
                    sentence_events=sentence_events,
                )
                timing_source = (
                    "WordBoundary"
                    if word_events
                    else ("SentenceBoundary" if sentence_events else "proportionnel")
                )
                logger.info(
                    "Voix off générée (%s) : %.2f s | %d mots (%s)",
                    active_voice,
                    duration,
                    len(word_timings),
                    timing_source,
                )

                # Keep narration squarely inside the active duration profile window
                if min_pacing_sec > 0 and max_pacing_sec < 900 and (duration < min_pacing_sec or duration > max_pacing_sec):
                    adjusted_rate = _compute_adjusted_rate(rate, duration, target_duration=target_pacing_sec)
                    if adjusted_rate != rate:
                        logger.info(
                            "Durée %.2fs hors fenêtre [%.1fs, %.1fs] : régénération au débit ajusté (%s → %s, cible ~%.1fs).",
                            duration,
                            min_pacing_sec,
                            max_pacing_sec,
                            rate,
                            adjusted_rate,
                            target_pacing_sec,
                        )
                        return synthesize_voiceover(
                            text=cleaned_text,
                            output_path=output_path,
                            voice=active_voice,
                            fallback_voice=fallback_voice,
                            rate=adjusted_rate,
                            pitch=pitch,
                            max_retries=2,
                            min_pacing_sec=0.0,
                            max_pacing_sec=999.0,
                            target_pacing_sec=target_pacing_sec,
                        )

                return duration, word_timings
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "Échec edge-tts avec %s (tentative %d/%d) : %s",
                    active_voice,
                    attempt,
                    attempts,
                    exc,
                )
                if attempt < attempts:
                    time.sleep(2.0 * (2 ** (attempt - 1)))

        if v_idx < len(voices_to_try) - 1:
            logger.warning("Bascule vers la voix de secours : %s", voices_to_try[v_idx + 1])

    raise RuntimeError(
        f"Échec de la synthèse vocale edge-tts ({', '.join(voices_to_try)}) : {last_error}"
    )


def allocate_scene_durations(
    scenes: Sequence[Scene],
    total_duration: float,
    min_scene_sec: float = 2.0,
) -> list[float]:
    """Distribute total duration across scenes proportionally to narration length."""
    if not scenes:
        raise ValueError("Aucune scène fournie pour répartir les durées.")
    if total_duration <= 0:
        raise ValueError("La durée totale doit être positive.")

    n = len(scenes)
    weights = [max(1, len(scene.narration)) for scene in scenes]
    total_weight = float(sum(weights))

    effective_min = min(min_scene_sec, total_duration / n)
    raw = [max(effective_min, total_duration * (w / total_weight)) for w in weights]
    scale = total_duration / sum(raw)
    durations = [round(d * scale, 4) for d in raw]
    diff = round(total_duration - sum(durations), 4)
    durations[-1] = round(durations[-1] + diff, 4)
    return durations


SPEAKER_VOICES: dict[str, tuple[str, str, str, str]] = {
    "hero": ("fr-FR-RemyMultilingualNeural", "+6%", "+10Hz", "fr-CA-AntoineNeural"),
    "villain": ("fr-FR-HenriNeural", "-6%", "-22Hz", "fr-BE-GerardNeural"),
    "ally": ("fr-FR-DeniseNeural", "+5%", "+6Hz", "fr-FR-VivienneMultilingualNeural"),
    "narrator": ("fr-CH-FabriceNeural", "-4%", "-10Hz", "fr-CA-JeanNeural"),
}


def synthesize_dialogue_voiceover(
    scenes: Sequence[Scene],
    output_path: Path,
    work_dir: Path,
    pause_sec: float = 0.15,
) -> tuple[float, list[WordTiming], list[float], list[Path]]:
    """Synthesize each scene with its character's voice, concat via FFmpeg, and return exact timings + line MP3s."""
    if not scenes:
        raise ValueError("Aucune scène fournie pour la synthèse de dialogue.")
    work_dir.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    line_paths: list[Path] = []
    line_durations: list[float] = []
    combined_timings: list[WordTiming] = []
    scene_durations: list[float] = []
    cursor = 0.0

    for idx, scene in enumerate(scenes):
        role = str(getattr(scene, "speaker", "narrator") or "narrator").strip().lower()
        voice, rate, pitch, fallback_voice = SPEAKER_VOICES.get(role, SPEAKER_VOICES["narrator"])
        line_mp3 = work_dir / f"line_{idx + 1:02d}_{role}.mp3"
        logger.info("Dialogue scène %d/%d [%s → %s, rate=%s, pitch=%s]", idx + 1, len(scenes), role, voice, rate, pitch)
        dur, words = synthesize_voiceover(
            text=scene.narration,
            output_path=line_mp3,
            voice=voice,
            fallback_voice=fallback_voice,
            rate=rate,
            pitch=pitch,
            max_retries=2,
            min_pacing_sec=0.0,
            max_pacing_sec=999.0,
            target_pacing_sec=5.0,
        )
        line_paths.append(line_mp3)
        line_durations.append(dur)
        for wt in words:
            combined_timings.append(
                WordTiming(
                    text=wt.text,
                    start=round(wt.start + cursor, 4),
                    end=round(wt.end + cursor, 4),
                )
            )
        gap = pause_sec if idx < len(scenes) - 1 else 0.0
        scene_durations.append(round(dur + gap, 4))
        cursor += dur + gap

    # Concatenate all character lines with crisp dramatic pauses via FFmpeg filter_complex
    cmd: list[str] = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for lp in line_paths:
        cmd.extend(["-i", str(lp)])

    filter_parts: list[str] = []
    concat_labels: list[str] = []
    for idx in range(len(line_paths)):
        a_label = f"[a{idx}]"
        filter_parts.append(f"[{idx}:a]aresample=24000,aformat=sample_fmts=fltp:channel_layouts=mono{a_label}")
        concat_labels.append(a_label)
        if idx < len(line_paths) - 1 and pause_sec > 0:
            s_label = f"[s{idx}]"
            filter_parts.append(f"anullsrc=r=24000:cl=mono,atrim=duration={pause_sec:.3f}{s_label}")
            concat_labels.append(s_label)

    filter_parts.append(f"{''.join(concat_labels)}concat=n={len(concat_labels)}:v=0:a=1[outa]")
    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[outa]",
            "-c:a",
            "libmp3lame",
            "-q:a",
            "2",
            str(output_path),
        ]
    )
    subprocess.run(cmd, check=True, capture_output=True, text=True)

    actual_total = get_media_duration(output_path)
    drift = round(actual_total - sum(scene_durations), 4)
    scene_durations[-1] = max(0.5, round(scene_durations[-1] + drift, 4))
    logger.info(
        "Dialogue multi-voix assemblé : %.2f s | %d scènes | %d mots synchronisés",
        actual_total,
        len(scenes),
        len(combined_timings),
    )
    return actual_total, combined_timings, scene_durations, line_paths
