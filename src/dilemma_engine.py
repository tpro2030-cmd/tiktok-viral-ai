"""Native 0-GPU Split-Screen 5s Countdown Dilemma ('Tu Préfères') viral TikTok engine."""

from __future__ import annotations

import logging
import math
import re
import struct
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from PIL import Image, ImageDraw, ImageFont

from src.config import (
    AUDIO_LRA_TARGET,
    AUDIO_LUFS_TARGET,
    AUDIO_TRUE_PEAK,
    BGM_VOLUME,
    FONTS_DIR,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    TARGET_FPS,
    TARGET_HEIGHT,
    TARGET_WIDTH,
)
from src.http_retry import is_retryable_api_error, retry_with_backoff
from src.scriptwriter import _parse_json_lenient
from src.sound_designer import generate_suspense_bed
from src.topic_selector import Topic
from src.tts_engine import synthesize_voiceover
from src.visual_engine import _try_fetch_stock_video

logger = logging.getLogger(__name__)

_HEAD_FONT_CANDIDATES = (
    str(FONTS_DIR / "Montserrat-Black.ttf"),
    "/usr/share/fonts/truetype/Montserrat-Black.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)

_DILEMMA_BG_QUERIES: tuple[tuple[str, str], ...] = (
    ("luxury sports car night", "money"),
    ("couple sunset beach", "city night"),
)


@dataclass
class DilemmaRound:
    """One polarized Red vs Blue 'Tu Préfères' dilemma round."""

    index: int
    option_red: str
    option_blue: str
    red_pct: int
    spoken_prompt: str
    spoken_reveal: str


@dataclass
class DilemmaScript:
    """Complete 3-round Split-Screen 3s Dilemma TikTok script."""

    topic: Topic
    intro_hook: str
    rounds: list[DilemmaRound]
    outro_cta: str
    cover_title: str
    cover_subtitle: str
    tiktok_description: str
    hashtags: list[str]
    story_question: str = "Tu choisis Rouge ou Bleu ?"
    story_option_a: str = "ROUGE"
    story_option_b: str = "BLEU"


def _clean_display_text(text: str) -> str:
    """Strip astral emojis and unsupported dingbats so Pillow never renders tofu boxes, keeping French accents."""
    cleaned_chars: list[str] = []
    for ch in str(text or ""):
        cp = ord(ch)
        if cp > 0xFFFF:
            continue
        if 0x2600 <= cp <= 0x27BF or 0xFE00 <= cp <= 0xFE0F or cp == 0x200D:
            continue
        if cp in (0x2018, 0x2019):
            cleaned_chars.append("'")
        elif cp in (0x201C, 0x201D):
            cleaned_chars.append('"')
        elif cp == 0x2026:
            cleaned_chars.append("...")
        else:
            cleaned_chars.append(ch)
    return re.sub(r"[ \t]+", " ", "".join(cleaned_chars)).strip()


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _HEAD_FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _write_boom_wav(out_wav: Path, sample_rate: int = 48000) -> Path:
    """Crisp 0.45s sub-boom hook SFX (pure Python WAV)."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    dur = 0.45
    total = int(sample_rate * dur)
    samples: list[int] = []
    phase = 0.0
    for i in range(total):
        t = i / sample_rate
        freq = 92.0 * math.exp(-t * 4.0) + 36.0
        phase += 2.0 * math.pi * freq / sample_rate
        env = min(1.0, t / 0.006) * math.exp(-t * 5.2)
        raw = math.sin(phase)
        val = raw + 0.25 * math.tanh(2.2 * raw)
        samples.append(max(-32767, min(32767, int(val * env * 27000))))
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return out_wav


def _write_tick_wav(out_wav: Path, sample_rate: int = 48000, pitch_mult: float = 1.0) -> Path:
    """Crisp mechanical countdown tick SFX with adjustable rising pitch (pure Python WAV)."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    dur = 0.09
    total = int(sample_rate * dur)
    f1 = 1150.0 * pitch_mult
    f2 = 2300.0 * pitch_mult
    samples = []
    for i in range(total):
        t = i / sample_rate
        env = math.exp(-t * 56.0)
        val = 0.8 * math.sin(2.0 * math.pi * f1 * t) + 0.3 * math.sin(2.0 * math.pi * f2 * t)
        samples.append(max(-32767, min(32767, int(val * env * 23000))))
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return out_wav


def _write_ding_wav(out_wav: Path, sample_rate: int = 48000) -> Path:
    """Bright game-show reveal ding SFX (pure Python WAV)."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    dur = 0.42
    total = int(sample_rate * dur)
    samples = []
    for i in range(total):
        t = i / sample_rate
        env = math.sin(math.pi * min(1.0, t / 0.008)) * math.exp(-t * 6.5)
        val = (
            0.55 * math.sin(2.0 * math.pi * 1046.5 * t)
            + 0.30 * math.sin(2.0 * math.pi * 1567.98 * t)
            + 0.18 * math.sin(2.0 * math.pi * 2093.0 * t)
        )
        samples.append(max(-32767, min(32767, int(val * env * 24000))))
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return out_wav


def _fallback_dilemma_script(topic: Topic) -> DilemmaScript:
    rounds = [
        DilemmaRound(
            index=1,
            option_red="Gagner 1 million aujourd'hui mais oublier ton amour",
            option_blue="Ne jamais devenir riche mais vivre un amour éternel",
            red_pct=38,
            spoken_prompt="Numéro un. Gagner un million aujourd'hui mais oublier ton amour... ou rester simple avec l'amour de ta vie ?",
            spoken_reveal="Soixante-deux pour cent choisissent l'amour éternel.",
        ),
        DilemmaRound(
            index=2,
            option_red="Lire dans les pensées de tes proches",
            option_blue="Ne jamais te faire mentir de toute ta vie",
            red_pct=34,
            spoken_prompt="Numéro deux. Lire dans les pensées de tes proches... ou ne plus jamais te faire mentir ?",
            spoken_reveal="Soixante-six pour cent préfèrent la vérité pure.",
        ),
        DilemmaRound(
            index=3,
            option_red="Recommencer ta vie à 10 ans avec ta mémoire",
            option_blue="Voir ton futur dans 10 ans pendant 1 minute",
            red_pct=71,
            spoken_prompt="Dernier dilemme. Recommencer à dix ans avec toute ta mémoire... ou voir ton futur pendant une minute ?",
            spoken_reveal="Soixante-et-onze pour cent veulent tout recommencer !",
        ),
    ]
    return DilemmaScript(
        topic=topic,
        intro_hook="Personne n'arrive à choisir les trois ! Tu es prêt ?",
        rounds=rounds,
        outro_cta="Écris tes trois choix en commentaire... et abonne-toi à Velox !",
        cover_title="3 DILEMMES IMPOSSIBLES",
        cover_subtitle="99% bloquent sur le dernier",
        tiktok_description="Rouge ou Bleu ? Écris tes 3 choix en commentaire (sans tricher) !",
        hashtags=["#velox", "#tupreferes", "#dilemme", "#debat", "#choix", "#pourtoi"],
        story_question="Ton choix sur le dilemme #1 ?",
        story_option_a="1 MILLION",
        story_option_b="AMOUR ETERNEL",
    )


def generate_dilemma_script(
    topic: Topic,
    history: Sequence[dict[str, Any]] | None = None,
    optimization_block: str = "",
) -> DilemmaScript:
    """Generate 3 escalating polarizing French 'Tu Préfères' dilemmas via Gemini 3.5 Flash-lite."""
    from google import genai

    recent_titles = [
        str(e.get("title", "")).strip()
        for e in (history or [])[-12:]
        if isinstance(e, dict) and e.get("title")
    ]
    avoid_block = (
        "\nÉVITE CES THÈMES DÉJÀ TRAITÉS :\n- " + "\n- ".join(recent_titles)
        if recent_titles
        else ""
    )

    prompt = f"""
Tu es le meilleur créateur TikTok France de **défis "Tu Préfères / Dilemme Impossible"** qui explosent les commentaires.
Crée **3 dilemmes de plus en plus difficiles et clivants** sur le thème : "{topic.title}" (amour, argent, loyauté, vérité, temps, famille).
{avoid_block}
{optimization_block}

RÈGLES STRICTES :
- **ZÉRO emoji** (texte français pur uniquement).
- Chaque `option_red` et `option_blue` doit faire **4 à 9 mots maximum** (ultra-lisible sur téléphone).
- `red_pct` : entier réaliste entre `22` et `78`.
- `spoken_prompt` : phrase courte et rythmée lue par le présentateur.
- `spoken_reveal` : phrase courte qui annonce le pourcentage gagnant.

RÉPONDS STRICTEMENT EN JSON VALIDE :
{{
  "intro_hook": "Phrase choc ultra courte (max 10 mots)",
  "rounds": [
    {{
      "option_red": "...",
      "option_blue": "...",
      "red_pct": 42,
      "spoken_prompt": "...",
      "spoken_reveal": "..."
    }}
  ],
  "outro_cta": "Écris tes 3 choix en commentaire et abonne-toi à Velox !",
  "cover_title": "3 DILEMMES IMPOSSIBLES",
  "cover_subtitle": "Presque personne n'est d'accord",
  "tiktok_description": "Question clivante courte pour lancer le débat en commentaires.",
  "hashtags": ["#velox", "#tupreferes", "#dilemme", "#debat", "#choix", "#pourtoi"],
  "story_question": "Tu choisis Rouge ou Bleu ?",
  "story_option_a": "ROUGE",
  "story_option_b": "BLEU"
}}
""".strip()

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        resp = retry_with_backoff(
            lambda: client.models.generate_content(model=GEMINI_MODEL, contents=prompt),
            label="Gemini Dilemma Script",
            max_attempts=3,
            should_retry=is_retryable_api_error,
        )
        raw = _parse_json_lenient(getattr(resp, "text", "") or "")
    except Exception as exc:
        logger.warning("Fallback Dilemma script suite à erreur Gemini : %s", exc)
        return _fallback_dilemma_script(topic)

    raw_rounds = raw.get("rounds") if isinstance(raw.get("rounds"), list) else []
    rounds: list[DilemmaRound] = []
    for i, item in enumerate(raw_rounds[:3]):
        if not isinstance(item, dict):
            continue
        opt_r = _clean_display_text(str(item.get("option_red", "")))
        opt_b = _clean_display_text(str(item.get("option_blue", "")))
        if not opt_r or not opt_b:
            continue
        try:
            pct = max(22, min(78, int(item.get("red_pct", 50))))
        except (TypeError, ValueError):
            pct = 50
        sp_p = _clean_display_text(str(item.get("spoken_prompt", ""))) or f"{opt_r}... ou {opt_b} ?"
        sp_r = _clean_display_text(str(item.get("spoken_reveal", ""))) or f"{max(pct, 100 - pct)} pour cent ont fait leur choix !"
        rounds.append(
            DilemmaRound(
                index=i + 1,
                option_red=opt_r,
                option_blue=opt_b,
                red_pct=pct,
                spoken_prompt=sp_p,
                spoken_reveal=sp_r,
            )
        )

    if len(rounds) < 3:
        return _fallback_dilemma_script(topic)

    hashtags = [
        h if str(h).startswith("#") else f"#{h}"
        for h in (raw.get("hashtags") or ["#velox", "#tupreferes", "#dilemme", "#debat", "#choix", "#pourtoi"])
        if str(h).strip()
    ][:7]

    return DilemmaScript(
        topic=topic,
        intro_hook=_clean_display_text(str(raw.get("intro_hook", "Tu préfères ? Personne n'est d'accord !"))),
        rounds=rounds,
        outro_cta=_clean_display_text(str(raw.get("outro_cta", "Écris tes 3 choix en commentaire et abonne-toi à Velox !"))),
        cover_title=_clean_display_text(str(raw.get("cover_title", "3 DILEMMES IMPOSSIBLES")))[:40],
        cover_subtitle=_clean_display_text(str(raw.get("cover_subtitle", "Presque personne n'est d'accord")))[:56],
        tiktok_description=_clean_display_text(str(raw.get("tiktok_description", "Rouge ou Bleu ? Écris tes 3 choix en commentaire !"))),
        hashtags=hashtags,
        story_question=_clean_display_text(str(raw.get("story_question", "Tu choisis Rouge ou Bleu ?"))),
        story_option_a=_clean_display_text(str(raw.get("story_option_a", rounds[0].option_red)))[:26],
        story_option_b=_clean_display_text(str(raw.get("story_option_b", rounds[0].option_blue)))[:26],
    )


def _wrap_pixel_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        cand = f"{cur} {word}"
        if draw.textbbox((0, 0), cand, font=font)[2] <= max_width:
            cur = cand
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines


def _fetch_dilemma_bg_clips(work_dir: Path) -> list[Path]:
    """Fetch up to 2 moving HD clips (top red half & bottom blue half) via Coverr / Pixabay / Pexels."""
    clips: list[Path] = []
    used_stock_ids: set[str] = set()
    disabled_providers: set[str] = set()
    error_counts: dict[str, int] = {}

    for idx, (primary_q, fallback_q) in enumerate(_DILEMMA_BG_QUERIES):
        dst = work_dir / f"dilemma_bg_{idx}.mp4"
        res = _try_fetch_stock_video(
            stock_query=primary_q,
            fallback_query=fallback_q,
            mp4_path=dst,
            used_stock_ids=used_stock_ids,
            disabled_providers=disabled_providers,
            error_counts=error_counts,
        )
        if res is not None:
            clip_path, _meta = res
            if clip_path.exists() and clip_path.stat().st_size > 50_000:
                clips.append(clip_path)

    logger.info("Fonds vidéo HD Dilemme chargés : %d clip(s) en mouvement.", len(clips))
    return clips


def _render_dilemma_frame(
    dilemma: DilemmaRound,
    total_rounds: int,
    countdown: int | None = None,
    reveal: bool = False,
    show_cta: bool = False,
    countdown_total: int = 3,
    translucent_bg: bool = False,
) -> Image.Image:
    """Render a bold 1080x1920 Red vs Blue Split-Screen card (translucent RGBA over moving clips or opaque RGB)."""
    tint_alpha = 175 if translucent_bg else 255
    img = Image.new("RGBA", (TARGET_WIDTH, TARGET_HEIGHT), (0, 0, 0, 0) if translucent_bg else (10, 12, 18, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    # Top red gradient (y=0..952)
    for y in range(0, 952, 4):
        f = y / 952.0
        r = int(218 - 58 * f)
        g = int(34 + 14 * (1.0 - f))
        b = int(52 + 24 * f)
        draw.rectangle((0, y, TARGET_WIDTH, y + 4), fill=(r, g, b, tint_alpha))

    # Bottom electric-blue gradient (y=968..1920)
    for y in range(968, TARGET_HEIGHT, 4):
        f = (y - 968) / (TARGET_HEIGHT - 968)
        r = int(14 + 12 * (1.0 - f))
        g = int(112 - 48 * f)
        b = int(242 - 72 * f)
        draw.rectangle((0, y, TARGET_WIDTH, y + 4), fill=(r, g, b, tint_alpha))

    # Opaque dark center divider
    draw.rectangle((0, 948, TARGET_WIDTH, 972), fill=(12, 14, 20, 255))
    if countdown is not None and countdown > 0:
        frac = max(0.0, min(1.0, countdown / float(max(1, countdown_total))))
        bar_w = int(TARGET_WIDTH * frac)
        draw.rectangle((0, 952, bar_w, 968), fill=(255, 215, 0, 255))

    pill_font = _load_font(30)
    opt_font = _load_font(56)
    pct_font = _load_font(104)
    center_font = _load_font(84)
    cta_font = _load_font(40)

    # Top pill "DILEMME X/3"
    draw.rounded_rectangle((330, 88, 750, 146), radius=29, fill=(10, 12, 18, 232))
    draw.text((540, 117), f"DILEMME {dilemma.index}/{total_rounds}", font=pill_font, fill=(255, 215, 0, 255), anchor="mm")

    # Option RED text centered in upper safe zone (y=240..720)
    red_lines = _wrap_pixel_text(draw, dilemma.option_red.upper(), opt_font, 860)[:4]
    ry = (450 if not reveal else 390) - (len(red_lines) * 66) // 2
    for ln in red_lines:
        for ox, oy in ((-3, -3), (3, -3), (-3, 3), (3, 3), (0, 5)):
            draw.text((540 + ox, ry + oy), ln, font=opt_font, fill=(0, 0, 0, 215), anchor="mm")
        draw.text((540, ry), ln, font=opt_font, fill=(255, 255, 255, 255), anchor="mm")
        ry += 68

    # Option BLUE text centered in lower safe zone (y=1080..1460 — above TikTok caption!)
    blue_lines = _wrap_pixel_text(draw, dilemma.option_blue.upper(), opt_font, 860)[:4]
    by = (1250 if not reveal else 1190) - (len(blue_lines) * 66) // 2
    for ln in blue_lines:
        for ox, oy in ((-3, -3), (3, -3), (-3, 3), (3, 3), (0, 5)):
            draw.text((540 + ox, by + oy), ln, font=opt_font, fill=(0, 0, 0, 215), anchor="mm")
        draw.text((540, by), ln, font=opt_font, fill=(255, 255, 255, 255), anchor="mm")
        by += 68

    # Huge percentage reveal badges
    if reveal:
        blue_pct = 100 - dilemma.red_pct
        draw.rounded_rectangle((360, 620, 720, 748), radius=34, fill=(10, 12, 18, 228))
        draw.text((540, 684), f"{dilemma.red_pct}%", font=pct_font, fill=(255, 215, 0, 255), anchor="mm")
        draw.rounded_rectangle((360, 1348, 720, 1476), radius=34, fill=(10, 12, 18, 228))
        draw.text((540, 1412), f"{blue_pct}%", font=pct_font, fill=(120, 240, 255, 255), anchor="mm")

    # Center circular badge: OU or countdown digit
    rad = 94
    cx, cy = 540, 960
    badge_bg = (255, 215, 0, 255) if (countdown is not None and countdown > 0) else (255, 255, 255, 255)
    draw.ellipse((cx - rad - 10, cy - rad - 10, cx + rad + 10, cy + rad + 10), fill=(10, 12, 18, 255))
    draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=badge_bg)
    badge_text = str(countdown) if (countdown is not None and countdown > 0) else "OU"
    draw.text((cx, cy + 4), badge_text, font=center_font, fill=(12, 14, 20, 255), anchor="mm")

    if show_cta:
        draw.rounded_rectangle((86, 1500, 994, 1592), radius=30, fill=(255, 215, 0, 255), outline=(12, 14, 20, 255), width=4)
        draw.text((540, 1546), "ECRIS TES 3 CHOIX !", font=cta_font, fill=(12, 14, 20, 255), anchor="mm")

    return img if translucent_bg else img.convert("RGB")


def build_dilemma_video(
    script: DilemmaScript,
    output_mp4: Path,
    work_dir: Path,
    countdown_sec: int = 3,
) -> tuple[Path, float, Path]:
    """Assemble a fast 22-28s 1080x1920 Split-Screen Dilemma MP4 over moving HD clips with 3s rising countdown."""
    work_dir.mkdir(parents=True, exist_ok=True)
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    frames_dir = work_dir / "frames"
    audio_dir = work_dir / "audio"
    frames_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)

    bg_clips = _fetch_dilemma_bg_clips(work_dir)
    use_translucent = len(bg_clips) > 0

    boom_wav = _write_boom_wav(audio_dir / "boom.wav")
    ding_wav = _write_ding_wav(audio_dir / "ding.wav")
    pitch_steps = (1.0, 1.15, 1.32, 1.48)
    tick_wavs: dict[int, Path] = {}
    for digit in range(countdown_sec, 0, -1):
        step_idx = min(len(pitch_steps) - 1, countdown_sec - digit)
        tick_wavs[digit] = _write_tick_wav(audio_dir / f"tick_{digit}.wav", pitch_mult=pitch_steps[step_idx])

    frame_events: list[tuple[Path, float]] = []
    audio_events: list[tuple[Path, float, float]] = [(boom_wav, 0.0, 0.72)]
    cursor = 0.0

    def _speak(label: str, text: str) -> tuple[Path, float]:
        out_mp3 = audio_dir / f"{label}.mp3"
        dur, _ = synthesize_voiceover(
            text=text,
            output_path=out_mp3,
            voice="fr-FR-HenriNeural",
            fallback_voice="fr-FR-RemyMultilingualNeural",
            rate="+18%",
            pitch="+4Hz",
            max_retries=2,
            min_pacing_sec=0.0,
            max_pacing_sec=999.0,
            target_pacing_sec=2.8,
        )
        return out_mp3, dur

    # Opaque RGB preview image for cover & Story Quiz cards
    cover_preview_png = work_dir / "dilemma_cover_bg.png"
    _render_dilemma_frame(
        script.rounds[0],
        len(script.rounds),
        countdown=None,
        reveal=False,
        countdown_total=countdown_sec,
        translucent_bg=False,
    ).save(cover_preview_png, format="PNG")

    # Intro hook over Round 1 card
    intro_mp3, intro_dur = _speak("intro", script.intro_hook)
    r1_png = frames_dir / "r1_prompt.png"
    _render_dilemma_frame(
        script.rounds[0],
        len(script.rounds),
        countdown=None,
        reveal=False,
        countdown_total=countdown_sec,
        translucent_bg=use_translucent,
    ).save(r1_png, format="PNG")
    intro_hold = round(intro_dur + 0.08, 3)
    frame_events.append((r1_png, intro_hold))
    audio_events.append((intro_mp3, cursor, 1.0))
    cursor += intro_hold

    for r in script.rounds:
        p_mp3, p_dur = _speak(f"r{r.index}_prompt", r.spoken_prompt)
        p_png = frames_dir / f"r{r.index}_prompt.png"
        if not p_png.exists():
            _render_dilemma_frame(
                r,
                len(script.rounds),
                countdown=None,
                reveal=False,
                countdown_total=countdown_sec,
                translucent_bg=use_translucent,
            ).save(p_png, format="PNG")
        p_hold = round(p_dur + 0.10, 3)
        frame_events.append((p_png, p_hold))
        audio_events.append((p_mp3, cursor, 1.0))
        cursor += p_hold

        # Rapid 3..2..1 countdown with rising-pitch mechanical ticks
        for digit in range(countdown_sec, 0, -1):
            c_png = frames_dir / f"r{r.index}_cd_{digit}.png"
            _render_dilemma_frame(
                r,
                len(script.rounds),
                countdown=digit,
                reveal=False,
                countdown_total=countdown_sec,
                translucent_bg=use_translucent,
            ).save(c_png, format="PNG")
            frame_events.append((c_png, 1.0))
            audio_events.append((tick_wavs[digit], cursor, 0.78))
            cursor += 1.0

        # Percentage reveal with bright ding SFX
        rev_mp3, rev_dur = _speak(f"r{r.index}_reveal", r.spoken_reveal)
        is_last = r.index == len(script.rounds)
        rev_png = frames_dir / f"r{r.index}_reveal.png"
        _render_dilemma_frame(
            r,
            len(script.rounds),
            countdown=None,
            reveal=True,
            show_cta=is_last,
            countdown_total=countdown_sec,
            translucent_bg=use_translucent,
        ).save(rev_png, format="PNG")
        hold_rev = round(max(1.4, rev_dur + 0.16), 3)
        frame_events.append((rev_png, hold_rev))
        audio_events.append((ding_wav, cursor, 0.74))
        audio_events.append((rev_mp3, cursor + 0.12, 1.0))
        cursor += hold_rev

    # Snappy outro CTA over final reveal card
    outro_mp3, outro_dur = _speak("outro", script.outro_cta)
    final_png = frames_dir / f"r{script.rounds[-1].index}_reveal.png"
    outro_hold = round(max(1.8, outro_dur + 0.30), 3)
    frame_events.append((final_png, outro_hold))
    audio_events.append((outro_mp3, cursor, 1.0))
    total_dur = round(cursor + outro_hold, 3)

    # Concat file for frames (repeat last frame once per FFmpeg concat spec)
    concat_txt = work_dir / "dilemma_concat.txt"
    lines = []
    for png_path, dur in frame_events:
        safe = str(png_path.resolve()).replace("'", r"\'")
        lines.append(f"file '{safe}'")
        lines.append(f"duration {dur:.4f}")
    last_safe = str(frame_events[-1][0].resolve()).replace("'", r"\'")
    lines.append(f"file '{last_safe}'")
    concat_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Mix upbeat BGM + host voices + boom + rising tick/ding SFX normalized to -14 LUFS
    bgm_wav = work_dir / "bgm_dilemma.wav"
    generate_suspense_bed(total_dur + 0.5, bgm_wav, seed=abs(hash(output_mp4.stem)) % 100_000, mood="upbeat")

    mix_cmd: list[str] = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(bgm_wav)]
    filter_parts: list[str] = [f"[0:a]aresample=48000,volume={BGM_VOLUME * 0.95:.3f}[m0]"]
    mix_labels = ["[m0]"]
    for idx_a, (ap, start_s, vol) in enumerate(audio_events, start=1):
        mix_cmd.extend(["-i", str(ap)])
        delay_ms = max(0, int(round(start_s * 1000)))
        lbl = f"[a{idx_a}]"
        filter_parts.append(
            f"[{idx_a}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={vol:.3f},adelay={delay_ms}|{delay_ms}{lbl}"
        )
        mix_labels.append(lbl)

    filter_parts.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,"
        f"loudnorm=I={AUDIO_LUFS_TARGET}:TP={AUDIO_TRUE_PEAK}:LRA={AUDIO_LRA_TARGET}[aout]"
    )
    master_wav = work_dir / "dilemma_master_audio.wav"
    mix_cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[aout]",
            "-t",
            f"{total_dur:.3f}",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(master_wav),
        ]
    )
    try:
        subprocess.run(mix_cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        logger.error("Erreur FFmpeg mix audio Dilemme : %s", (exc.stderr or "")[-800:])
        raise

    # Final H.264 1080x1920 30fps video (dual moving vstack clips under translucent Red/Blue tint!)
    cmd: list[str] = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    vf_parts: list[str] = []
    if use_translucent:
        top_clip = bg_clips[0]
        bot_clip = bg_clips[1] if len(bg_clips) > 1 else bg_clips[0]
        cmd.extend(["-stream_loop", "-1", "-i", str(top_clip), "-stream_loop", "-1", "-i", str(bot_clip)])
        cmd.extend(["-f", "concat", "-safe", "0", "-i", str(concat_txt), "-i", str(master_wav)])
        audio_idx = 3
        half_h = TARGET_HEIGHT // 2
        vf_parts.extend(
            [
                f"[0:v]scale={TARGET_WIDTH}:{half_h}:force_original_aspect_ratio=increase,crop={TARGET_WIDTH}:{half_h},fps={TARGET_FPS},setsar=1,format=rgba[topv]",
                f"[1:v]scale={TARGET_WIDTH}:{half_h}:force_original_aspect_ratio=increase,crop={TARGET_WIDTH}:{half_h},fps={TARGET_FPS},setsar=1,format=rgba[botv]",
                "[topv][botv]vstack=inputs=2[bgraw]",
                "[2:v]fps=30,format=rgba[ov]",
                "[bgraw][ov]overlay=0:0:shortest=1[bg]",
            ]
        )
    else:
        cmd.extend(["-f", "concat", "-safe", "0", "-i", str(concat_txt), "-i", str(master_wav)])
        audio_idx = 1
        vf_parts.append(f"[0:v]scale={TARGET_WIDTH}:{TARGET_HEIGHT},fps={TARGET_FPS},format=rgba[bg]")

    vf_parts.extend(
        [
            f"color=c=0xFFD700:s={TARGET_WIDTH}x10:r={TARGET_FPS}:d={total_dur:.3f},format=rgba,colorchannelmixer=aa=0.95[pbar]",
            f"[bg][pbar]overlay=x='-w+(w*min(t/{total_dur:.3f},1))':y=0:shortest=1,format=yuv420p[vout]",
        ]
    )

    cmd.extend(
        [
            "-filter_complex",
            ";".join(vf_parts),
            "-map",
            "[vout]",
            "-map",
            f"{audio_idx}:a:0",
            "-t",
            f"{total_dur:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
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
            str(output_mp4),
        ]
    )
    logger.info(
        "Assemblage vidéo Dilemme Split-Screen rapide (%d rounds, %d clips HD, %.1fs)...",
        len(script.rounds),
        len(bg_clips),
        total_dur,
    )
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        logger.error("Erreur FFmpeg rendu vidéo Dilemme : %s", (exc.stderr or "")[-800:])
        raise
    return output_mp4, total_dur, cover_preview_png
