"""FFmpeg video assembly: Ken Burns, xfade transitions, ASS burn-in, and -14 LUFS loudness."""

from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Sequence

from src.config import (
    AUDIO_LRA_TARGET,
    AUDIO_LUFS_TARGET,
    AUDIO_TRUE_PEAK,
    TAIL_PAD_SEC,
    TARGET_FPS,
    TARGET_HEIGHT,
    TARGET_WIDTH,
)

logger = logging.getLogger(__name__)

XFADE_TRANSITIONS = ("fade", "smoothleft", "smoothright", "fadeblack", "dissolve")


def escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape a filesystem path for use inside an FFmpeg filter argument (e.g. ass=...)."""
    raw = str(path.resolve())
    return (
        raw.replace("\\", "\\\\")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace(",", r"\,")
        .replace("[", r"\[")
        .replace("]", r"\]")
    )


def compute_xfade_plan(
    scene_base_durations: Sequence[float],
    transition_sec: float = 0.4,
) -> tuple[list[float], list[float]]:
    """Return (clip_durations, xfade_offsets) so final merged duration equals sum(base_durations).

    For clips i < N - 1, clip duration is extended by `transition_sec` to overlap with clip i+1.
    """
    n = len(scene_base_durations)
    if n == 0:
        raise ValueError("scene_base_durations ne peut pas être vide.")
    if n == 1:
        return [round(scene_base_durations[0], 4)], []

    eff_t = min(transition_sec, min(scene_base_durations) * 0.4)
    clip_durations: list[float] = []
    for idx, base in enumerate(scene_base_durations):
        extra = eff_t if idx < n - 1 else 0.0
        clip_durations.append(round(base + extra, 4))

    offsets: list[float] = []
    cumulative = 0.0
    for k in range(1, n):
        cumulative += clip_durations[k - 1]
        offset = round(cumulative - k * eff_t, 4)
        offsets.append(max(0.1, offset))

    return clip_durations, offsets


def _normalize_audio_loudness(input_audio: Path, output_audio: Path, pad_sec: float = TAIL_PAD_SEC) -> Path:
    """Normalize narration audio to -14 LUFS using 2-pass loudnorm (with 1-pass fallback)."""
    output_audio.parent.mkdir(parents=True, exist_ok=True)
    base_filter = (
        f"loudnorm=I={AUDIO_LUFS_TARGET}:TP={AUDIO_TRUE_PEAK}:LRA={AUDIO_LRA_TARGET}"
    )

    # Pass 1: measure loudness
    measure_cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_audio),
        "-af",
        f"{base_filter}:print_format=json",
        "-f",
        "null",
        "-",
    ]
    logger.info("Normalisation audio passe 1/2 (mesure LUFS cible %.1f)...", AUDIO_LUFS_TARGET)
    measure_res = subprocess.run(measure_cmd, capture_output=True, text=True)
    measured: dict[str, str] | None = None
    if measure_res.returncode == 0:
        match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", measure_res.stderr, flags=re.DOTALL)
        if match:
            try:
                measured = json.loads(match.group(0))
            except json.JSONDecodeError:
                measured = None

    if measured:
        af_filter = (
            f"{base_filter}"
            f":measured_I={measured['input_i']}"
            f":measured_TP={measured['input_tp']}"
            f":measured_LRA={measured['input_lra']}"
            f":measured_thresh={measured['input_thresh']}"
            f":offset={measured['target_offset']}"
            f":linear=true"
            f",apad=pad_dur={pad_sec:.2f}"
        )
        logger.info("Normalisation audio passe 2/2 (application linéaire -14 LUFS)...")
    else:
        logger.warning("Mesure loudnorm JSON indisponible ; utilisation du mode 1 passe.")
        af_filter = f"{base_filter},apad=pad_dur={pad_sec:.2f}"

    apply_cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_audio),
        "-af",
        af_filter,
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(output_audio),
    ]
    subprocess.run(apply_cmd, check=True, capture_output=True, text=True)
    return output_audio


def _build_ken_burns_expr(pattern_idx: int, frames: int) -> tuple[str, str, str]:
    """Return (z_expr, x_expr, y_expr) for 6 varied, smooth Ken Burns motions."""
    denom = max(1, frames - 1)
    mode = pattern_idx % 6
    if mode == 0:
        # Smooth zoom in centered
        return (
            f"1+0.14*on/{denom}",
            "iw/2-(iw/zoom/2)",
            "ih/2-(ih/zoom/2)",
        )
    if mode == 1:
        # Smooth zoom out centered
        return (
            f"1.14-0.14*on/{denom}",
            "iw/2-(iw/zoom/2)",
            "ih/2-(ih/zoom/2)",
        )
    if mode == 2:
        # Subtle pan left-to-right at gentle zoom
        return (
            "1.12",
            f"(iw-iw/zoom)*on/{denom}",
            "ih/2-(ih/zoom/2)",
        )
    if mode == 3:
        # Subtle pan right-to-left at gentle zoom
        return (
            "1.12",
            f"(iw-iw/zoom)*(1-on/{denom})",
            "ih/2-(ih/zoom/2)",
        )
    if mode == 4:
        # Gentle vertical drift upward with subtle zoom-in
        return (
            f"1.06+0.08*on/{denom}",
            "iw/2-(iw/zoom/2)",
            f"(ih-ih/zoom)*(1-on/{denom})",
        )
    # Gentle vertical drift downward with subtle zoom-out
    return (
        f"1.14-0.08*on/{denom}",
        "iw/2-(iw/zoom/2)",
        f"(ih-ih/zoom)*on/{denom}",
    )


def _render_scene_clip(image_path: Path, duration_sec: float, pattern_idx: int, output_clip: Path) -> Path:
    """Render one 1080x1920 30fps H.264 clip with high-res jitter-free Ken Burns motion."""
    frames = max(2, int(round(duration_sec * TARGET_FPS)))
    z_expr, x_expr, y_expr = _build_ken_burns_expr(pattern_idx, frames)

    # Upscale to 2x internal resolution (2160x3840) before zoompan to prevent rounding jitter
    vf = (
        f"scale=2160:3840:force_original_aspect_ratio=increase,"
        f"crop=2160:3840,"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s={TARGET_WIDTH}x{TARGET_HEIGHT}:fps={TARGET_FPS},"
        f"setsar=1,format=yuv420p"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-loop",
        "1",
        "-i",
        str(image_path),
        "-vf",
        vf,
        "-t",
        f"{duration_sec:.4f}",
        "-r",
        str(TARGET_FPS),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(output_clip),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return output_clip


def build_video(
    scene_images: Sequence[Path],
    scene_base_durations: Sequence[float],
    audio_path: Path,
    ass_path: Path,
    output_mp4_path: Path,
    work_dir: Path,
    transition_sec: float = 0.4,
) -> Path:
    """Assemble scene images, audio, cinema vignette, and ASS subtitles into the final 1080x1920 MP4."""
    if len(scene_images) != len(scene_base_durations):
        raise ValueError("Le nombre d'images ne correspond pas au nombre de durées.")
    if not scene_images:
        raise ValueError("Aucune image de scène fournie pour le montage.")

    work_dir.mkdir(parents=True, exist_ok=True)
    output_mp4_path.parent.mkdir(parents=True, exist_ok=True)

    # Add tail pad to last scene so it aligns with padded normalized audio
    padded_durations = list(scene_base_durations)
    padded_durations[-1] = round(padded_durations[-1] + TAIL_PAD_SEC, 4)

    # Pass 1: Normalize audio to -14 LUFS
    norm_audio_path = work_dir / "narration_norm.wav"
    _normalize_audio_loudness(audio_path, norm_audio_path, pad_sec=TAIL_PAD_SEC)

    # Pass 2: Render individual Ken Burns clips
    eff_t = min(transition_sec, min(padded_durations) * 0.4) if len(padded_durations) > 1 else 0.0
    clip_durations, offsets = compute_xfade_plan(padded_durations, transition_sec=eff_t)
    clips_dir = work_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)

    clip_paths: list[Path] = []
    for idx, (img_path, dur) in enumerate(zip(scene_images, clip_durations)):
        clip_path = clips_dir / f"clip_{idx:02d}.mp4"
        logger.info("Rendu clip Ken Burns %d/%d (%.2fs)...", idx + 1, len(scene_images), dur)
        _render_scene_clip(img_path, dur, idx, clip_path)
        clip_paths.append(clip_path)

    # Pass 3: Build xfade + cinema grade + vignette + ASS burn-in filter_complex script
    filter_parts: list[str] = []
    for i in range(len(clip_paths)):
        # Normalize timebase and fps to prevent xfade timebase mismatch errors
        filter_parts.append(f"[{i}:v]settb=AVTB,fps={TARGET_FPS},format=yuv420p[v{i}]")

    prev_label = "v0"
    for k in range(1, len(clip_paths)):
        out_label = f"xf{k}"
        transition = XFADE_TRANSITIONS[(k - 1) % len(XFADE_TRANSITIONS)]
        offset = offsets[k - 1]
        filter_parts.append(
            f"[{prev_label}][v{k}]xfade=transition={transition}:duration={eff_t:.4f}:offset={offset:.4f}[{out_label}]"
        )
        prev_label = out_label

    escaped_ass = escape_ffmpeg_filter_path(ass_path)
    # Apply unifying cinema contrast & vignette BEFORE subtitles so text stays crisp and bright
    filter_parts.append(
        f"[{prev_label}]eq=contrast=1.08:saturation=1.05:brightness=-0.02,vignette=PI/4,ass='{escaped_ass}'[vout]"
    )

    filter_script_path = work_dir / "filter_complex.txt"
    filter_script_path.write_text(";\n".join(filter_parts) + "\n", encoding="utf-8")

    cmd: list[str] = ["ffmpeg", "-y"]
    for clip_path in clip_paths:
        cmd.extend(["-i", str(clip_path)])
    audio_input_idx = len(clip_paths)
    cmd.extend(["-i", str(norm_audio_path)])
    cmd.extend(
        [
            "-filter_complex_script",
            str(filter_script_path),
            "-map",
            "[vout]",
            "-map",
            f"{audio_input_idx}:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(TARGET_FPS),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            "-shortest",
            str(output_mp4_path),
        ]
    )

    logger.info("Assemblage final FFmpeg (xfade + sous-titres .ass + audio -14 LUFS)...")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        logger.error("Erreur FFmpeg :\n%s", result.stderr[-2500:])
        raise RuntimeError(f"Échec de l'assemblage FFmpeg (code {result.returncode}).")

    logger.info("Vidéo finale générée : %s", output_mp4_path)
    return output_mp4_path
