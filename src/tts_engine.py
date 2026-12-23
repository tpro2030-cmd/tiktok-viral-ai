"""French voice-over synthesis using edge-tts (fr-FR-HenriNeural)."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import time
from pathlib import Path
from typing import Sequence

import edge_tts

from src.config import TARGET_MIN_DURATION_SEC, TTS_RATE, TTS_VOICE
from src.scriptwriter import Scene

logger = logging.getLogger(__name__)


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


async def _run_edge_tts(text: str, output_path: Path, voice: str, rate: str) -> None:
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    await communicate.save(str(output_path))


def synthesize_voiceover(
    text: str,
    output_path: Path,
    voice: str = TTS_VOICE,
    rate: str = TTS_RATE,
    max_retries: int = 3,
    min_duration_sec: float = 62.5,
) -> float:
    """Generate French MP3 narration and return its duration in seconds."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cleaned_text = text.strip()
    if not cleaned_text:
        raise ValueError("Le texte de narration est vide.")

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            logger.info("Génération voix off edge-tts (%s, vitesse=%s, tentative %d/%d)...", voice, rate, attempt, max_retries)
            asyncio.run(_run_edge_tts(cleaned_text, output_path, voice, rate))
            if not output_path.exists() or output_path.stat().st_size < 1024:
                raise RuntimeError("Le fichier audio généré est vide ou invalide.")
            duration = get_media_duration(output_path)
            logger.info("Voix off générée : %.2f s (%s)", duration, output_path.name)

            # Safety adjustment if the faster voice spoke slightly too quickly
            if duration < min_duration_sec and rate == TTS_RATE:
                logger.info(
                    "Durée audio %.2fs < %.1fs : régénération à vitesse normale (+0%%) pour atteindre %.0f-85s.",
                    duration,
                    min_duration_sec,
                    TARGET_MIN_DURATION_SEC,
                )
                natural_duration = synthesize_voiceover(
                    text=cleaned_text,
                    output_path=output_path,
                    voice=voice,
                    rate="+0%",
                    max_retries=2,
                    min_duration_sec=0.0,
                )
                return natural_duration
            return duration
        except Exception as exc:
            last_error = exc
            logger.warning("Échec edge-tts (tentative %d/%d) : %s", attempt, max_retries, exc)
            if attempt < max_retries:
                time.sleep(2.0 * attempt)

    raise RuntimeError(f"Échec de la synthèse vocale edge-tts après {max_retries} tentatives : {last_error}")


def allocate_scene_durations(
    scenes: Sequence[Scene],
    total_duration: float,
    min_scene_sec: float = 1.8,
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
    # Keep exact sum matching total_duration
    diff = round(total_duration - sum(durations), 4)
    durations[-1] = round(durations[-1] + diff, 4)
    return durations
