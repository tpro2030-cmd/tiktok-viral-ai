"""FFmpeg video assembly: hybrid HD clips/AI images, Ken Burns, xfade, suspense BGM+SFX, progress bar, ASS, -14 LUFS."""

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
    BGM_VOLUME,
    FONTS_DIR,
    POLLINATIONS_HEIGHT,
    SFX_VOLUME,
    TAIL_PAD_SEC,
    TARGET_FPS,
    TARGET_HEIGHT,
    TARGET_WIDTH,
)
from src.sound_designer import generate_suspense_bed, generate_transition_sfx

logger = logging.getLogger(__name__)

XFADE_TRANSITIONS = ("smoothleft", "fade", "smoothright", "wipeleft", "dissolve", "wiperight", "fadeblack")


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
    transition_sec: float = 0.25,
) -> tuple[list[float], list[float]]:
    """Return (clip_durations, xfade_offsets) so final merged duration equals sum(base_durations)."""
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


def _mix_and_normalize_audio(
    voice_audio: Path,
    bgm_audio: Path,
    sfx_audio: Path,
    output_audio: Path,
    pad_sec: float = TAIL_PAD_SEC,
) -> Path:
    """Mix voice + suspense bed + transition SFX, then normalize to -14 LUFS (2-pass loudnorm)."""
    output_audio.parent.mkdir(parents=True, exist_ok=True)
    raw_mix_path = output_audio.parent / "premix.wav"

    mix_cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(voice_audio),
        "-i",
        str(bgm_audio),
        "-i",
        str(sfx_audio),
        "-filter_complex",
        (
            f"[0:a]aresample=48000,apad=pad_dur={pad_sec:.2f},volume=1.0[v];"
            f"[1:a]aresample=48000,volume={BGM_VOLUME:.3f}[m];"
            f"[2:a]aresample=48000,volume={SFX_VOLUME:.3f}[s];"
            f"[v][m][s]amix=inputs=3:duration=first:dropout_transition=2:normalize=0[aout]"
        ),
        "-map",
        "[aout]",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(raw_mix_path),
    ]
    logger.info("Mixage audio (voix + musique suspense %.0f%% + SFX %.0f%%)...", BGM_VOLUME * 100, SFX_VOLUME * 100)
    subprocess.run(mix_cmd, check=True, capture_output=True, text=True)

    base_filter = (
        f"loudnorm=I={AUDIO_LUFS_TARGET}:TP={AUDIO_TRUE_PEAK}:LRA={AUDIO_LRA_TARGET}"
    )
    measure_cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(raw_mix_path),
        "-af",
        f"{base_filter}:print_format=json",
        "-f",
        "null",
        "-",
    ]
    logger.info("Normalisation audio passe 1/2 (cible %.1f LUFS)...", AUDIO_LUFS_TARGET)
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
        )
        logger.info("Normalisation audio passe 2/2 (application linéaire %.1f LUFS)...", AUDIO_LUFS_TARGET)
    else:
        logger.warning("Mesure loudnorm JSON indisponible ; utilisation du mode 1 passe.")
        af_filter = base_filter

    apply_cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(raw_mix_path),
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
    """Return (z_expr, x_expr, y_expr) for hook punch-in + 6 varied cinema camera motions."""
    denom = max(1, frames - 1)
    if pattern_idx == 0:
        # Scene 1 viral hook: crisp punch-in zoom centered
        return (f"1+0.11*on/{denom}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)")
    mode = (pattern_idx - 1) % 6
    if mode == 0:
        # Smooth zoom-in
        return (f"1+0.08*on/{denom}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)")
    if mode == 1:
        # Smooth zoom-out
        return (f"1.08-0.08*on/{denom}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)")
    if mode == 2:
        # Pan left -> right
        return ("1.07", f"(iw-iw/zoom)*on/{denom}", "ih/2-(ih/zoom/2)")
    if mode == 3:
        # Pan right -> left
        return ("1.07", f"(iw-iw/zoom)*(1-on/{denom})", "ih/2-(ih/zoom/2)")
    if mode == 4:
        # Diagonal zoom-in drift
        return (
            f"1.02+0.07*on/{denom}",
            f"(iw-iw/zoom)*(0.2+0.6*on/{denom})",
            f"(ih-ih/zoom)*(0.3+0.4*on/{denom})",
        )
    # Vertical tilt + zoom-out
    return (
        f"1.09-0.06*on/{denom}",
        "iw/2-(iw/zoom/2)",
        f"(ih-ih/zoom)*(0.7-0.4*on/{denom})",
    )


def build_scene_filter(frames: int, pattern_idx: int) -> str:
    """Build FFmpeg filter cropping 1080x2120->1080x1920 (top/center) then applying Ken Burns."""
    z_expr, x_expr, y_expr = _build_ken_burns_expr(pattern_idx, frames)
    return (
        f"scale={TARGET_WIDTH}:{POLLINATIONS_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={TARGET_WIDTH}:{TARGET_HEIGHT}:0:0,"
        f"scale=2160:3840,"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s={TARGET_WIDTH}x{TARGET_HEIGHT}:fps={TARGET_FPS},"
        f"setsar=1,format=yuv420p"
    )


def build_final_filter_parts(
    clip_count: int,
    offsets: Sequence[float],
    eff_t: float,
    total_dur: float,
    ass_path: Path,
    fonts_dir: Path = FONTS_DIR,
) -> list[str]:
    """Build the Pass-3 FFmpeg filter_complex graph (xfade + vignette + gold progress bar + ASS)."""
    parts: list[str] = []
    for i in range(clip_count):
        parts.append(f"[{i}:v]settb=AVTB,fps={TARGET_FPS},format=yuv420p[v{i}]")

    prev_label = "v0"
    for k in range(1, clip_count):
        out_label = f"xf{k}"
        transition = XFADE_TRANSITIONS[(k - 1) % len(XFADE_TRANSITIONS)]
        offset = offsets[k - 1]
        parts.append(
            f"[{prev_label}][v{k}]xfade=transition={transition}:duration={eff_t:.4f}:offset={offset:.4f}[{out_label}]"
        )
        prev_label = out_label

    safe_dur = max(1.0, total_dur)
    parts.append(
        f"[{prev_label}]eq=contrast=1.06:saturation=1.05:brightness=-0.01,vignette=PI/4[graded]"
    )
    # Sleek 8px gold (#FFD700) retention progress bar at the top edge
    parts.append(
        f"color=c=0xFFD700:s={TARGET_WIDTH}x8:r={TARGET_FPS}:d={safe_dur:.4f},"
        f"format=rgba,colorchannelmixer=aa=0.9[pbar]"
    )
    parts.append(
        f"[graded][pbar]overlay=x='-w+(w*min(t/{safe_dur:.4f},1))':y=0:shortest=1[withbar]"
    )

    escaped_ass = escape_ffmpeg_filter_path(ass_path)
    escaped_fontsdir = escape_ffmpeg_filter_path(fonts_dir)
    parts.append(
        f"[withbar]ass=filename='{escaped_ass}':fontsdir='{escaped_fontsdir}'[vout]"
    )
    return parts


def _probe_video_meta(path: Path) -> tuple[int, int, float]:
    """Return (width, height, duration_sec) for a video clip via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height:format=duration",
        "-of",
        "json",
        str(path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        meta = json.loads(res.stdout)
        streams = meta.get("streams") or []
        if not streams:
            return TARGET_WIDTH, TARGET_HEIGHT, 0.0
        w = int(streams[0].get("width", TARGET_WIDTH) or TARGET_WIDTH)
        h = int(streams[0].get("height", TARGET_HEIGHT) or TARGET_HEIGHT)
        dur = float((meta.get("format") or {}).get("duration", 0.0) or 0.0)
        return w, h, dur
    except Exception:
        return TARGET_WIDTH, TARGET_HEIGHT, 0.0


def build_video_clip_filter(src_w: int, src_h: int, is_animated: bool) -> str:
    """Build FFmpeg video filter for animated talking-character clips or stock B-roll."""
    if is_animated and src_w > 0 and src_h > 0:
        ratio = src_w / float(src_h)
        if 0.80 <= ratio <= 1.25:
            # Square/near-square lip-sync output (e.g. EchoMimic 512x512): blurred 9:16 backdrop
            return (
                f"split[bg][fg];"
                f"[bg]scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase,"
                f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},boxblur=28:6,eq=brightness=-0.18[b];"
                f"[fg]scale={TARGET_WIDTH}:{TARGET_WIDTH}:force_original_aspect_ratio=decrease[f];"
                f"[b][f]overlay=(W-w)/2:(H-h)/2-60,"
                f"tpad=stop_mode=clone:stop_duration=3.0,"
                f"setsar=1,fps={TARGET_FPS},format=yuv420p"
            )
        return (
            f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},"
            f"tpad=stop_mode=clone:stop_duration=3.0,"
            f"setsar=1,fps={TARGET_FPS},format=yuv420p"
        )
    return (
        f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},"
        f"setsar=1,fps={TARGET_FPS},format=yuv420p"
    )


def _render_scene_clip(asset_path: Path, duration_sec: float, pattern_idx: int, output_clip: Path) -> Path:
    """Render one 1080x1920 30fps H.264 clip from an animated MP4, stock B-roll MP4, or 1080x2120 image."""
    if asset_path.suffix.lower() == ".mp4":
        is_animated = asset_path.stem.endswith("_anim")
        src_w, src_h, _ = _probe_video_meta(asset_path)
        vf = build_video_clip_filter(src_w, src_h, is_animated=is_animated)
        cmd = ["ffmpeg", "-y"]
        # Never loop lip-sync animated clips so speech never resets to frame 0 during pauses/xfades
        if not is_animated:
            cmd.extend(["-stream_loop", "-1"])
        cmd.extend(
            [
                "-i",
                str(asset_path),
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
        )
    else:
        frames = max(2, int(round(duration_sec * TARGET_FPS)))
        vf = build_scene_filter(frames, pattern_idx)
        cmd = [
            "ffmpeg",
            "-y",
            "-loop",
            "1",
            "-i",
            str(asset_path),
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
    transition_sec: float = 0.25,
    tail_pad_sec: float = TAIL_PAD_SEC,
    bgm_mood: str = "emotional_piano",
) -> Path:
    """Assemble hybrid video/image scenes, BGM+SFX mix, progress bar, and ASS into 1080x1920 MP4."""
    if len(scene_images) != len(scene_base_durations):
        raise ValueError("Le nombre de scènes ne correspond pas au nombre de durées.")
    if not scene_images:
        raise ValueError("Aucun asset de scène fourni pour le montage.")

    work_dir.mkdir(parents=True, exist_ok=True)
    output_mp4_path.parent.mkdir(parents=True, exist_ok=True)

    effective_pad = max(0.2, float(tail_pad_sec))
    padded_durations = list(scene_base_durations)
    padded_durations[-1] = round(padded_durations[-1] + effective_pad, 4)
    total_dur = round(sum(padded_durations), 4)

    eff_t = min(transition_sec, min(padded_durations) * 0.4) if len(padded_durations) > 1 else 0.0
    clip_durations, offsets = compute_xfade_plan(padded_durations, transition_sec=eff_t)

    # Pass 1: Procedural BGM matching Viral Lab mood + synchronized SFX + mix + -14 LUFS normalization
    bgm_path = work_dir / "bgm_suspense.wav"
    sfx_path = work_dir / "sfx_transitions.wav"
    mid_twist = offsets[len(offsets) // 2] if len(offsets) >= 4 else None
    generate_suspense_bed(total_dur, bgm_path, seed=abs(hash(output_mp4_path.stem)) % 100_000, mood=bgm_mood)
    generate_transition_sfx(total_dur, offsets, sfx_path, mid_twist_time=mid_twist, mood=bgm_mood)

    norm_audio_path = work_dir / "master_audio_norm.wav"
    _mix_and_normalize_audio(audio_path, bgm_path, sfx_path, norm_audio_path, pad_sec=effective_pad)

    # Pass 2: Render individual 1080x1920 30fps clips (real Pexels MP4 or Ken Burns AI PNG)
    clips_dir = work_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    clip_paths: list[Path] = []
    for idx, (asset_path, dur) in enumerate(zip(scene_images, clip_durations)):
        clip_path = clips_dir / f"clip_{idx:02d}.mp4"
        kind = "vidéo HD" if asset_path.suffix.lower() == ".mp4" else "Ken Burns"
        logger.info("Rendu clip %s %d/%d (%.2fs)...", kind, idx + 1, len(scene_images), dur)
        _render_scene_clip(asset_path, dur, idx, clip_path)
        clip_paths.append(clip_path)

    # Pass 3: xfade + cinema grade + vignette + gold progress bar + Montserrat-Black ASS subtitles
    filter_parts = build_final_filter_parts(
        clip_count=len(clip_paths),
        offsets=offsets,
        eff_t=eff_t,
        total_dur=total_dur,
        ass_path=ass_path,
        fonts_dir=FONTS_DIR,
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

    logger.info("Assemblage final FFmpeg (xfade + BGM/SFX + barre de rétention dorée + ASS Montserrat-Black + -14 LUFS)...")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        logger.error("Erreur FFmpeg :\n%s", result.stderr[-2500:])
        raise RuntimeError(f"Échec de l'assemblage FFmpeg (code {result.returncode}).")

    logger.info("Vidéo finale Velox générée : %s", output_mp4_path)
    return output_mp4_path
