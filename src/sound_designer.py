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


def _add_felt_piano_note(
    buffer: list[float],
    freq: float,
    start_sec: float,
    duration_sec: float = 3.2,
    gain: float = 0.24,
) -> None:
    """Layer a warm soft-hammer felt-piano note with gentle attack and organic decay."""
    total_len = len(buffer)
    start_idx = max(0, int(round(start_sec * SAMPLE_RATE)))
    n = min(total_len - start_idx, int(round(duration_sec * SAMPLE_RATE)))
    if n <= 0:
        return
    two_pi = 2.0 * math.pi
    inv_sr = 1.0 / SAMPLE_RATE
    w1 = two_pi * freq * inv_sr
    w2 = w1 * 2.0
    w3 = w1 * 3.0
    attack_n = max(1, int(0.015 * SAMPLE_RATE))
    decay_k = 1.45 * inv_sr
    for k in range(n):
        env = (k / attack_n) if k < attack_n else math.exp(-(k - attack_n) * decay_k)
        val = math.sin(k * w1) + 0.22 * math.sin(k * w2 + 0.15) + 0.06 * math.sin(k * w3 + 0.3)
        buffer[start_idx + k] += gain * env * val


def _add_warm_pad_chord(
    buffer: list[float],
    bass_freq: float,
    fifth_freq: float,
    start_sec: float,
    duration_sec: float = 4.3,
    gain: float = 0.19,
) -> None:
    """Layer a soft breathing string pad beneath a chord bar."""
    total_len = len(buffer)
    start_idx = max(0, int(round(start_sec * SAMPLE_RATE)))
    n = min(total_len - start_idx, int(round(duration_sec * SAMPLE_RATE)))
    if n <= 0:
        return
    two_pi = 2.0 * math.pi
    inv_sr = 1.0 / SAMPLE_RATE
    wb = two_pi * bass_freq * inv_sr
    wf = two_pi * fifth_freq * inv_sr
    inv_n = 1.0 / max(1, n - 1)
    for k in range(n):
        p = k * inv_n
        swell = math.sin(math.pi * p) ** 0.75
        buffer[start_idx + k] += gain * swell * (math.sin(k * wb) + 0.5 * math.sin(k * wf + 0.6))


def _generate_upbeat_bed(duration_sec: float, samples: list[float], detune: float) -> None:
    """Synthesize a bright, playful major plucked arpeggio + bouncy bass for Talking Fruits & Quizzes."""
    progressions = (
        # C major upbeat: C -> G -> Am -> F
        (
            (130.81, (261.63, 329.63, 392.00, 440.00)),
            (98.00, (196.00, 246.94, 293.66, 392.00)),
            (110.00, (220.00, 261.63, 329.63, 392.00)),
            (87.31, (174.61, 220.00, 261.63, 349.23)),
        ),
    )
    prog = progressions[0]
    bar_sec = 2.0
    t = 0.0
    bar_idx = 0
    while t < duration_sec:
        bass_f, notes = prog[bar_idx % len(prog)]
        # Soft bouncy bass on beats 0 and 1.0
        for b_off in (0.0, 1.0):
            if t + b_off >= duration_sec:
                break
            _add_felt_piano_note(
                samples,
                freq=bass_f * detune,
                start_sec=t + b_off,
                duration_sec=0.55,
                gain=0.22,
            )
        for n_idx, note_f in enumerate(notes):
            note_start = t + n_idx * 0.5
            if note_start >= duration_sec:
                break
            _add_felt_piano_note(
                samples,
                freq=note_f * detune,
                start_sec=note_start,
                duration_sec=0.65,
                gain=0.20 if n_idx % 2 == 0 else 0.16,
            )
        t += bar_sec
        bar_idx += 1


def _generate_suspense_drone_bed(duration_sec: float, samples: list[float], detune: float) -> None:
    """Synthesize a dark cinematic minor drone with subtle 96 BPM tension pulse."""
    total_samples = len(samples)
    two_pi = 2.0 * math.pi
    inv_sr = 1.0 / SAMPLE_RATE
    freqs = (73.42 * detune, 110.0 * detune, 174.61 * detune, 261.63 * detune)
    w0, w1, w2, w3 = (two_pi * f * inv_sr for f in freqs)
    lfo_w = two_pi * 0.11 * inv_sr
    beat_hz = 96.0 / 60.0
    pulse_w = two_pi * 56.0 * inv_sr
    for i in range(total_samples):
        swell = 0.72 + 0.28 * math.sin(i * lfo_w)
        drone = (
            0.40 * math.sin(i * w0)
            + 0.22 * math.sin(i * w1 + 0.4)
            + 0.14 * math.sin(i * w2 + 1.1)
            + 0.08 * math.sin(i * w3 + 2.0)
        ) * swell
        phase_beat = (i * beat_hz * inv_sr) % 1.0
        beat_env = math.exp(-phase_beat * 14.0) if phase_beat < 0.35 else 0.0
        heartbeat = 0.22 * beat_env * math.sin(i * pulse_w)
        samples[i] = drone + heartbeat


def generate_suspense_bed(
    duration_sec: float,
    output_path: Path,
    seed: int = 42,
    mood: str = "emotional_piano",
) -> Path:
    """Synthesize procedural cinema BGM matching `mood` ('emotional_piano' | 'upbeat' | 'suspense')."""
    total_samples = max(1, int(round(duration_sec * SAMPLE_RATE)))
    samples = [0.0] * total_samples

    rng = random.Random(seed)
    detune = rng.uniform(0.996, 1.004)
    active_mood = (mood or "emotional_piano").strip().lower()

    if active_mood == "upbeat":
        _generate_upbeat_bed(duration_sec, samples, detune)
        label_fr = "enjouée / pop rythmée"
    elif active_mood == "suspense":
        _generate_suspense_drone_bed(duration_sec, samples, detune)
        label_fr = "suspense sombre"
    else:
        # Emotional minor cinema progressions: (bass, fifth, [arpeggio chord notes])
        progressions = (
            (
                # A minor: Am -> F -> C -> G
                (110.00, 164.81, (220.00, 261.63, 329.63, 261.63)),
                (87.31, 130.81, (174.61, 220.00, 261.63, 220.00)),
                (130.81, 196.00, (261.63, 329.63, 392.00, 329.63)),
                (98.00, 146.83, (196.00, 246.94, 293.66, 246.94)),
            ),
            (
                # D minor: Dm -> Bb -> F -> C
                (73.42, 110.00, (293.66, 349.23, 440.00, 349.23)),
                (116.54, 174.61, (233.08, 293.66, 349.23, 293.66)),
                (87.31, 130.81, (174.61, 220.00, 261.63, 220.00)),
                (130.81, 196.00, (261.63, 329.63, 392.00, 329.63)),
            ),
        )
        prog = progressions[abs(int(seed)) % len(progressions)]
        bar_sec = 4.0
        t = 0.0
        bar_idx = 0
        while t < duration_sec:
            bass_f, fifth_f, notes = prog[bar_idx % len(prog)]
            _add_warm_pad_chord(
                samples,
                bass_freq=bass_f * detune,
                fifth_freq=fifth_f * detune,
                start_sec=t,
                duration_sec=bar_sec + 0.35,
                gain=0.19,
            )
            for n_idx, note_f in enumerate(notes):
                note_start = t + n_idx * 1.0
                if note_start >= duration_sec:
                    break
                _add_felt_piano_note(
                    samples,
                    freq=note_f * detune,
                    start_sec=note_start,
                    duration_sec=3.1,
                    gain=0.25 if n_idx == 0 else 0.19,
                )
            t += bar_sec
            bar_idx += 1
        label_fr = "émotionnelle (piano feutré + pad)"

    # Smooth fade-in & fade-out
    fade_in = min(total_samples, int((0.35 if active_mood == "upbeat" else 0.8) * SAMPLE_RATE))
    fade_out = min(total_samples, int((1.0 if active_mood == "upbeat" else 1.8) * SAMPLE_RATE))
    for i in range(fade_in):
        samples[i] *= i / max(1, fade_in)
    for i in range(fade_out):
        idx = total_samples - 1 - i
        samples[idx] *= i / max(1, fade_out)

    _write_wav_mono(output_path, samples, peak_target=0.72)
    logger.info("Musique cinématique %s générée : %s (%.1fs)", label_fr, output_path.name, duration_sec)
    return output_path


def _add_sub_boom(buffer: list[float], start_sec: float, duration_sec: float = 0.75, gain: float = 0.45) -> None:
    """Layer a gentle warm cinematic low swell at start_sec."""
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
        freq = 58.0 - 24.0 * progress  # warm 58 Hz -> 34 Hz swell
        phase += two_pi * freq * inv_sr
        attack = min(1.0, t / 0.08)
        decay = math.exp(-progress * 3.4)
        buffer[idx] += gain * attack * decay * math.sin(phase)


def _add_whoosh(buffer: list[float], center_sec: float, duration_sec: float = 0.20, gain: float = 0.26, seed: int = 0) -> None:
    """Layer a whisper-soft low-pass filtered air transition centered at center_sec."""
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
        bell = math.sin(math.pi * progress) ** 1.8
        alpha = 0.03 + 0.16 * math.sin(math.pi * progress)
        white = rng.uniform(-1.0, 1.0)
        lp = lp + alpha * (white - lp)
        buffer[idx] += gain * bell * lp * 2.0


def generate_transition_sfx(
    duration_sec: float,
    transition_times: Sequence[float],
    output_path: Path,
    mid_twist_time: float | None = None,
    mood: str = "emotional_piano",
) -> Path:
    """Generate synchronized intro cue, scene cut SFX, and mid-video shift matching `mood`."""
    total_samples = max(1, int(round(duration_sec * SAMPLE_RATE)))
    buffer = [0.0] * total_samples
    active_mood = (mood or "emotional_piano").strip().lower()

    if active_mood == "suspense":
        intro_gain, cut_gain, twist_gain = 0.90, 0.48, 0.65
    elif active_mood == "upbeat":
        intro_gain, cut_gain, twist_gain = 0.52, 0.34, 0.45
    else:
        intro_gain, cut_gain, twist_gain = 0.45, 0.26, 0.38

    _add_sub_boom(buffer, start_sec=0.0, duration_sec=0.75, gain=intro_gain)
    for idx, t in enumerate(transition_times):
        _add_whoosh(buffer, center_sec=float(t), duration_sec=0.20, gain=cut_gain, seed=100 + idx)
    if mid_twist_time is not None and 5.0 < mid_twist_time < duration_sec - 4.0:
        _add_sub_boom(buffer, start_sec=mid_twist_time, duration_sec=0.60, gain=twist_gain)

    _write_wav_mono(output_path, buffer, peak_target=0.74 if active_mood == "suspense" else 0.68)
    logger.info(
        "Piste SFX (%s) générée : %s (intro + %d cuts%s)",
        active_mood,
        output_path.name,
        len(transition_times),
        " + twist" if mid_twist_time else "",
    )
    return output_path
