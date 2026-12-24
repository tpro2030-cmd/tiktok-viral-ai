"""Quality assurance checks for rendered Velox MP4 videos using ffprobe."""

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.config import MAX_DURATION_SEC, MIN_DURATION_SEC, TARGET_HEIGHT, TARGET_WIDTH

logger = logging.getLogger(__name__)


@dataclass
class QAResult:
    """Structured result of FFprobe QA validation."""

    passed: bool
    path: Path
    width: int = 0
    height: int = 0
    duration: float = 0.0
    video_codec: str = ""
    audio_codec: str = ""
    sample_rate: int = 0
    channels: int = 0
    file_size_mb: float = 0.0
    errors: list[str] = field(default_factory=list)


def evaluate_probe_data(
    video_path: Path,
    probe_data: dict[str, Any],
    file_size_bytes: int,
    expected_width: int = TARGET_WIDTH,
    expected_height: int = TARGET_HEIGHT,
    min_duration_sec: float = MIN_DURATION_SEC,
    max_duration_sec: float = MAX_DURATION_SEC,
    soft_max_warn_sec: float = 65.5,
) -> QAResult:
    """Evaluate parsed ffprobe JSON metadata against TikTok Content Posting v2 specs."""
    errors: list[str] = []
    streams = probe_data.get("streams", []) or []
    fmt = probe_data.get("format", {}) or {}

    if file_size_bytes <= 0:
        errors.append("Le fichier MP4 est vide.")

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    width = int(video_stream.get("width", 0) or 0) if video_stream else 0
    height = int(video_stream.get("height", 0) or 0) if video_stream else 0
    video_codec = str(video_stream.get("codec_name", "")) if video_stream else ""

    if not video_stream:
        errors.append("Aucune piste vidéo détectée.")
    else:
        if width != expected_width or height != expected_height:
            errors.append(
                f"Résolution invalide : {width}x{height} (attendu : {expected_width}x{expected_height})."
            )
        if video_codec and video_codec.lower() != "h264":
            errors.append(f"Codec vidéo inattendu : {video_codec} (attendu : h264).")

    audio_codec = str(audio_stream.get("codec_name", "")) if audio_stream else ""
    sample_rate = int(audio_stream.get("sample_rate", 0) or 0) if audio_stream else 0
    channels = int(audio_stream.get("channels", 0) or 0) if audio_stream else 0

    if not audio_stream:
        errors.append("Aucune piste audio détectée.")
    else:
        if audio_codec and audio_codec.lower() != "aac":
            errors.append(f"Codec audio inattendu : {audio_codec} (attendu : aac).")
        if sample_rate <= 0:
            errors.append("Fréquence d'échantillonnage audio invalide.")
        if channels <= 0:
            errors.append("Nombre de canaux audio invalide.")

    duration_raw = fmt.get("duration") or (video_stream.get("duration") if video_stream else 0)
    try:
        duration = float(duration_raw or 0.0)
    except (TypeError, ValueError):
        duration = 0.0

    if duration < min_duration_sec:
        errors.append(
            f"Durée insuffisante : {duration:.2f}s (minimum requis : {min_duration_sec:.1f}s)."
        )
    elif duration > max_duration_sec:
        errors.append(
            f"Durée excessive : {duration:.2f}s (maximum autorisé : {max_duration_sec:.1f}s)."
        )
    elif duration > soft_max_warn_sec:
        logger.warning(
            "Durée légèrement au-dessus de la cible idéale (seuil %.1fs) : %.2fs (vidéo conservée pour la continuité).",
            soft_max_warn_sec,
            duration,
        )

    return QAResult(
        passed=len(errors) == 0,
        path=video_path,
        width=width,
        height=height,
        duration=round(duration, 2),
        video_codec=video_codec,
        audio_codec=audio_codec,
        sample_rate=sample_rate,
        channels=channels,
        file_size_mb=round(file_size_bytes / (1024 * 1024), 2),
        errors=errors,
    )


def check_video(
    video_path: Path,
    expected_width: int = TARGET_WIDTH,
    expected_height: int = TARGET_HEIGHT,
    min_duration_sec: float = MIN_DURATION_SEC,
    max_duration_sec: float = MAX_DURATION_SEC,
    soft_max_warn_sec: float = 65.5,
) -> QAResult:
    """Inspect rendered MP4 via ffprobe and verify resolution, H.264/AAC codecs, duration, and audio."""
    if not video_path.exists():
        return QAResult(
            passed=False,
            path=video_path,
            errors=[f"Fichier introuvable : {video_path}"],
        )

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        return QAResult(
            passed=False,
            path=video_path,
            errors=[f"ffprobe a échoué : {proc.stderr.strip()}"],
        )

    try:
        probe_data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return QAResult(
            passed=False,
            path=video_path,
            errors=[f"Sortie JSON ffprobe invalide : {exc}"],
        )

    result = evaluate_probe_data(
        video_path=video_path,
        probe_data=probe_data,
        file_size_bytes=video_path.stat().st_size,
        expected_width=expected_width,
        expected_height=expected_height,
        min_duration_sec=min_duration_sec,
        max_duration_sec=max_duration_sec,
        soft_max_warn_sec=soft_max_warn_sec,
    )

    if result.passed:
        logger.info(
            "QA VALIDÉ ✅ %s | %dx%d | %.2fs | vidéo=%s | audio=%s (%dHz, %dch) | %.2f Mo",
            video_path.name,
            result.width,
            result.height,
            result.duration,
            result.video_codec,
            result.audio_codec,
            result.sample_rate,
            result.channels,
            result.file_size_mb,
        )
    else:
        logger.error("QA ÉCHOUÉ ❌ %s : %s", video_path.name, " ; ".join(result.errors))

    return result
