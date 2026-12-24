"""Zero-dependency procedural royalty-free cinema sound design (BGM bed + hook boom + whoosh SFX)."""

from __future__ import annotations

import array
import logging
import math
import random
import wave
from pathlib import Path
from typing import Sequence

logger = logging.getLogger(__name__)

SAMPLE_RATE = 22050
MAX_INT16 = 32767


def _write_wav_mono(path: Path, samples: list[float], peak_target: float = 0.75) -> Path:
    """Normalize floating-point samples to peak_target and write 16-bit mono PCM WAV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = max((abs(x) for x in samples), default=0.0)
    scale = (peak_target / peak) if peak > 1e-6 else 0.0
    pcm = array.array(
        "h",
        (max(-MAX_INT16, min(MAX_INT16, int(x * scale * MAX_INT16))) for x in samples),
    )
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())
    return path


def generate_suspense_bed(duration_sec: float, output_path: Path, seed: int = 42) -> Path:
    """Synthesize a dark, breathing cinematic minor drone with subtle tension pulse."""
    total_samples = max(1, int(round(duration_sec * SAMPLE_RATE)))
    two_pi = 2.0 * math.pi
    inv_sr = 1.0 / SAMPLE_RATE

    # Slight harmonic pitch detuning per video for organic richness
    rng = random.Random(seed)
    detune = rng.uniform(0.992, 1.008)
    freqs = (73.42 * detune, 110.0 * detune, 174.61 * detune, 261.63 * detune)
    amps = (0.42, 0.24, 0.16, 0.08)

    fade_in = int(0.4 * SAMPLE_RATE)
    fade_out = int(1.2 * SAMPLE_RATE)
    beat_hz = 96.0 / 60.0  # ~96 BPM subtle tension heartbeat

    w0, w1, w2, w3 = (two_pi * f * inv_sr for f in freqs)
    lfo_w = two_pi * 0.11 * inv_sr
    beat_w = two_pi * beat_hz * inv_sr
    pulse_w = two_pi * 56.0 * inv_sr

    samples = [0.0] * total_samples
    for i in range(total_samples):
        # Slow cinematic swell
        swell = 0.72 + 0.28 * math.sin(i * lfo_w)
        drone = (
            amps[0] * math.sin(i * w0)
            + amps[1] * math.sin(i * w1 + 0.4)
            + amps[2] * math.sin(i * w2 + 1.1)
            + amps[3] * math.sin(i * w3 + 2.0)
        ) * swell

        # Soft muffled low heartbeat pulse
        phase_beat = (i * beat_hz * inv_sr) % 1.0
        beat_env = math.exp(-phase_beat * 14.0) if phase_beat < 0.35 else 0.0
        heartbeat = 0.22 * beat_env * math.sin(i * pulse_w)

        env = 1.0
        if i < fade_in:
            env = i / max(1, fade_in)
        elif i >= total_samples - fade_out:
            env = max(0.0, (total_samples - i) / max(1, fade_out))

        samples[i] = (drone + heartbeat) * env

    _write_wav_mono(output_path, samples, peak_target=0.72)
    logger.info("Musique d'ambiance suspense générée : %s (%.1fs)", output_path.name, duration_sec)
    return output_path


def _add_sub_boom(buffer: list[float], start_sec: float, duration_sec: float = 0.85, gain: float = 1.0) -> None:
    """Layer a deep cinematic sub-bass pitch drop at start_sec."""
    total_len = len(buffer)
    start_idx = max(0, int(round(start_sec * SAMPLE_RATE)))
    n = int(round(duration_sec * SAMPLE_RATE))
    if start_idx >= total_len:
        return
    two_pi = 2.0 * math.pi
    inv_sr = 1.0 / SAMPLE_RATE
    phase = 0.0
    end_idx = min(total_len, start_idx + n)
    for idx in range(start_idx, end_idx):
        t = (idx - start_idx) * inv_sr
        progress = t / max(1e-6, duration_sec)
        freq = 62.0 - 32.0 * progress  # 62 Hz -> 30 Hz drop
        phase += two_pi * freq * inv_sr
        attack = min(1.0, t / 0.015)
        decay = math.exp(-progress * 4.2)
        buffer[idx] += gain * attack * decay * math.sin(phase)


def _add_whoosh(buffer: list[float], center_sec: float, duration_sec: float = 0.22, gain: float = 0.55, seed: int = 0) -> None:
    """Layer a soft low-pass filtered noise whoosh centered at center_sec."""
    total_len = len(buffer)
    n = int(round(duration_sec * SAMPLE_RATE))
    start_idx = int(round(center_sec * SAMPLE_RATE)) - n // 2
    rng = random.Random(seed)
    lp = 0.0
    for k in range(n):
        idx = start_idx + k
        if idx < 0 or idx >= total_len:
            continue
        progress = k / max(1, n - 1)
        bell = math.sin(math.pi * progress) ** 1.6  # smooth Hanning-like envelope
        # Sweep filter alpha gently upward then downward for air movement feel
        alpha = 0.04 + 0.22 * math.sin(math.pi * progress)
        white = rng.uniform(-1.0, 1.0)
        lp = lp + alpha * (white - lp)
        buffer[idx] += gain * bell * lp * 2.2


def generate_transition_sfx(
    duration_sec: float,
    transition_times: Sequence[float],
    output_path: Path,
    mid_twist_time: float | None = None,
) -> Path:
    """Generate synchronized hook boom, transition whooshes, and mid-video impact track."""
    total_samples = max(1, int(round(duration_sec * SAMPLE_RATE)))
    buffer = [0.0] * total_samples

    # 1. Scroll-stopping hook boom right at 0.0s
    _add_sub_boom(buffer, start_sec=0.0, duration_sec=0.85, gain=1.0)

    # 2. Soft whoosh on every scene transition
    for idx, t in enumerate(transition_times):
        _add_whoosh(buffer, center_sec=float(t), duration_sec=0.22, gain=0.52, seed=100 + idx)

    # 3. Subtle mid-video retention impact
    if mid_twist_time is not None and 5.0 < mid_twist_time < duration_sec - 4.0:
        _add_sub_boom(buffer, start_sec=mid_twist_time, duration_sec=0.65, gain=0.68)

    _write_wav_mono(output_path, buffer, peak_target=0.80)
    logger.info(
        "Piste SFX générée : %s (hook boom + %d whooshes%s)",
        output_path.name,
        len(transition_times),
        " + twist impact" if mid_twist_time else "",
    )
    return output_path
