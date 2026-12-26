"""High-action 0-GPU iOS SMS / iMessage Drama video engine (18-24s, multi-clip HD action background, floating bubbles, boom SFX, shake, 128 BPM beat)."""

from __future__ import annotations

import logging
import math
import random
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

_BODY_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    str(FONTS_DIR / "Montserrat-Black.ttf"),
)
_REG_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)
_HEAD_FONT_CANDIDATES = (
    str(FONTS_DIR / "Montserrat-Black.ttf"),
    "/usr/share/fonts/truetype/Montserrat-Black.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)

_AVATAR_PALETTE: tuple[tuple[int, int, int], ...] = (
    (255, 45, 85),
    (52, 130, 245),
    (145, 85, 240),
    (24, 170, 145),
    (235, 125, 45),
)

_SMS_BG_QUERIES: tuple[tuple[str, str], ...] = (
    ("night car driving city", "city night traffic"),
    ("woman phone night", "smartphone dark"),
    ("neon street night", "night city lights"),
    ("rain window night", "city rain night"),
    ("running night street", "dark street lights"),
)


@dataclass
class SmsMessage:
    """Single text bubble in an iMessage-style drama conversation."""

    speaker: str  # "them" | "me"
    text: str
    time_label: str = "23:14"


@dataclass
class SmsDramaScript:
    """Complete script for a fast-paced 0-GPU iOS SMS Drama viral TikTok."""

    topic: Topic
    contact_name: str
    contact_initials: str
    avatar_color: tuple[int, int, int]
    hook_banner: str
    sender_gender: str  # "male" | "female"
    contact_gender: str  # "male" | "female"
    messages: list[SmsMessage]
    cover_title: str
    cover_subtitle: str
    tiktok_description: str
    hashtags: list[str]
    story_question: str = "Qui a tort dans cette histoire ?"
    story_option_a: str = "LUI"
    story_option_b: str = "ELLE"


def _clean_display_text(text: str) -> str:
    """Strip astral emojis and unsupported dingbats so Pillow never draws tofu boxes, keeping French accents."""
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
    out = re.sub(r"[ \t]+", " ", "".join(cleaned_chars))
    return out.strip()


def _load_font(candidates: Sequence[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _write_sms_sfx_wav(kind: str, out_wav: Path, sample_rate: int = 48000) -> Path:
    """Generate crisp pure-Python procedural iOS SMS & Vine-boom sound effects."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    if kind == "boom":
        dur = 0.55
        total = int(sample_rate * dur)
        samples: list[int] = []
        phase = 0.0
        for i in range(total):
            t = i / sample_rate
            freq = 92.0 * math.exp(-t * 3.8) + 34.0
            phase += 2.0 * math.pi * freq / sample_rate
            env = min(1.0, t / 0.006) * math.exp(-t * 4.5)
            raw = math.sin(phase)
            val = raw + 0.25 * math.tanh(2.4 * raw)
            samples.append(max(-32767, min(32767, int(val * env * 28000))))
    elif kind == "received":
        dur = 0.20
        total = int(sample_rate * dur)
        samples = []
        for i in range(total):
            t = i / sample_rate
            if t < 0.08:
                env = math.sin(math.pi * min(1.0, t / 0.008)) * math.exp(-t * 18.0)
                val = 0.65 * math.sin(2.0 * math.pi * 880.0 * t) + 0.22 * math.sin(2.0 * math.pi * 1760.0 * t)
            else:
                dt = t - 0.08
                env = math.sin(math.pi * min(1.0, dt / 0.008)) * math.exp(-dt * 16.0)
                val = 0.72 * math.sin(2.0 * math.pi * 1320.0 * dt) + 0.25 * math.sin(2.0 * math.pi * 2640.0 * dt)
            samples.append(max(-32767, min(32767, int(val * env * 23000))))
    elif kind == "sent":
        dur = 0.12
        total = int(sample_rate * dur)
        samples = []
        for i in range(total):
            t = i / sample_rate
            frac = t / dur
            freq = 500.0 + 500.0 * (frac ** 0.7)
            env = math.sin(math.pi * frac) ** 0.75
            val = math.sin(2.0 * math.pi * freq * t)
            samples.append(max(-32767, min(32767, int(val * env * 15000))))
    else:  # typing subtle double tap
        dur = 0.12
        total = int(sample_rate * dur)
        samples = []
        for i in range(total):
            t = i / sample_rate
            hit1 = math.exp(-((t - 0.015) ** 2) / 0.00004)
            hit2 = math.exp(-((t - 0.075) ** 2) / 0.00004)
            val = hit1 * math.sin(2.0 * math.pi * 640.0 * t) + hit2 * math.sin(2.0 * math.pi * 720.0 * t)
            samples.append(max(-32767, min(32767, int(val * 8000))))

    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return out_wav


def _fallback_sms_script(topic: Topic) -> SmsDramaScript:
    msgs = [
        SmsMessage("them", "Pourquoi tu as supprimé la notif de Lucas ?", "23:41"),
        SmsMessage("me", "Calme-toi, c'est juste mon cousin.", "23:41"),
        SmsMessage("them", "Il t'a écrit : efface vite avant qu'il rentre.", "23:42"),
        SmsMessage("me", "Attends, tu as fouillé mon tel ?", "23:42"),
        SmsMessage("them", "Avoue tout maintenant !", "23:42"),
        SmsMessage("me", "Il préparait ta fête surprise pour tes 30 ans.", "23:43"),
        SmsMessage("them", "Oh non... dis-moi que c'est pas vrai.", "23:43"),
    ]
    return SmsDramaScript(
        topic=topic,
        contact_name="Camille",
        contact_initials="CA",
        avatar_color=_AVATAR_PALETTE[0],
        hook_banner="ELLE A FOUILLE SON TELEPHONE A 23H41",
        sender_gender="male",
        contact_gender="female",
        messages=msgs,
        cover_title="ELLE A FOUILLE SON TEL",
        cover_subtitle="Le twist final retourne tout",
        tiktok_description="Elle a lu le mauvais SMS et a tout gâché... Qui a tort : LUI ou ELLE ? Dis-le en commentaire !",
        hashtags=["#velox", "#sms", "#histoire", "#couple", "#twist", "#pourtoi"],
        story_question="Qui a tort dans cet échange ?",
        story_option_a="ELLE (trop jalouse)",
        story_option_b="LUI (trop mystérieux)",
    )


def generate_sms_script(
    topic: Topic,
    history: Sequence[dict[str, Any]] | None = None,
    optimization_block: str = "",
) -> SmsDramaScript:
    """Generate a hyper-punchy 7-8 message French iOS SMS drama script using Gemini 3.5 Flash-lite."""
    from google import genai

    recent_titles = [
        str(e.get("title", "")).strip()
        for e in (history or [])[-12:]
        if isinstance(e, dict) and e.get("title")
    ]
    avoid_block = (
        "\nÉVITE CES SUJETS DÉJÀ TRAITÉS :\n- " + "\n- ".join(recent_titles)
        if recent_titles
        else ""
    )

    prompt = f"""
Tu es le meilleur scénariste TikTok France de **conversations SMS / iMessage explosives** (18 à 24 secondes, 500K+ vues).
Écris un échange SMS **ultra-tendu, nerveux et choc** inspiré de : "{topic.title}".
{avoid_block}
{optimization_block}

RÈGLES STRICTES :
- Choisis un drama qui déclenche des commentaires immédiats : trahison, mensonge découvert, veille de mariage, secret de famille, mauvais numéro.
- **7 à 8 messages ULTRA-COURTS et EXPLOSIFS** (**4 à 10 mots maximum par bulle** — rythme TikTok nerveux, ZÉRO blabla, ZÉRO emoji).
- **Message 1 (`them`)** : claque émotionnelle immédiate dès 0.0 s (accusation/choc brutal, jamais "Salut ça va ?").
- Alterne `them` (gris à gauche) et `me` (bleu à droite).
- **Messages 6 à 8** : **TWIST CHOC** qui retourne toute l'histoire et force le débat ("Qui a tort ?").
- `sender_gender` et `contact_gender` : `"male"` ou `"female"` (privilégie un duo mixte `"male"` / `"female"` pour 2 voix très contrastées !).
- `hook_banner` : titre choc ultra-court (4 à 7 mots, MAJUSCULES, sans emoji).
- `contact_name` : prénom français réaliste (ex: Clara, Inès, Thomas, Karim, Sofia, Julie, Maxime).

RÉPONDS STRICTEMENT EN JSON VALIDE :
{{
  "contact_name": "Clara",
  "hook_banner": "IL A LAISSE SON TEL DEVERROUILLE",
  "sender_gender": "male",
  "contact_gender": "female",
  "messages": [
    {{"speaker": "them", "text": "...", "time_label": "23:14"}},
    {{"speaker": "me", "text": "...", "time_label": "23:14"}}
  ],
  "cover_title": "4 à 6 mots chocs",
  "cover_subtitle": "Sous-titre court de 4 à 7 mots",
  "tiktok_description": "Accroche courte + question clivante (ex: Qui a tort : LUI ou ELLE ?)",
  "hashtags": ["#velox", "#sms", "#histoire", "#twist", "#debat", "#pourtoi"],
  "story_question": "Qui a tort dans cette histoire ?",
  "story_option_a": "LUI",
  "story_option_b": "ELLE"
}}
""".strip()

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        resp = retry_with_backoff(
            lambda: client.models.generate_content(model=GEMINI_MODEL, contents=prompt),
            label="Gemini SMS Drama",
            max_attempts=3,
            should_retry=is_retryable_api_error,
        )
        raw = _parse_json_lenient(getattr(resp, "text", "") or "")
    except Exception as exc:
        logger.warning("Fallback SMS script suite à erreur Gemini : %s", exc)
        return _fallback_sms_script(topic)

    raw_msgs = raw.get("messages") if isinstance(raw.get("messages"), list) else []
    messages: list[SmsMessage] = []
    for i, item in enumerate(raw_msgs[:8]):
        if not isinstance(item, dict):
            continue
        spk = str(item.get("speaker", "them")).strip().lower()
        spk = "me" if spk in ("me", "moi", "sender", "blue") else "them"
        txt = _clean_display_text(str(item.get("text", "")))
        if not txt:
            continue
        tlbl = _clean_display_text(str(item.get("time_label", ""))) or f"23:{14 + i // 2:02d}"
        messages.append(SmsMessage(speaker=spk, text=txt, time_label=tlbl))

    if len(messages) < 6:
        logger.warning("Script SMS trop court (%d msgs) ; utilisation du scénario de secours.", len(messages))
        return _fallback_sms_script(topic)

    contact_name = _clean_display_text(str(raw.get("contact_name", "Clara")))[:18] or "Clara"
    initials = "".join(part[0] for part in contact_name.split()[:2]).upper()
    if len(initials) < 2 and len(contact_name) >= 2:
        initials = contact_name[:2].upper()
    avatar_color = _AVATAR_PALETTE[abs(hash(contact_name)) % len(_AVATAR_PALETTE)]
    sender_g = "female" if str(raw.get("sender_gender", "male")).lower().startswith("f") else "male"
    contact_g = "male" if str(raw.get("contact_gender", "female")).lower().startswith("m") else "female"

    hashtags = [
        h if str(h).startswith("#") else f"#{h}"
        for h in (raw.get("hashtags") or ["#velox", "#sms", "#histoire", "#twist", "#debat", "#pourtoi"])
        if str(h).strip()
    ][:7]

    return SmsDramaScript(
        topic=topic,
        contact_name=contact_name,
        contact_initials=initials or "VX",
        avatar_color=avatar_color,
        hook_banner=_clean_display_text(str(raw.get("hook_banner", "LIS JUSQU'AU TWIST FINAL"))).upper()[:46],
        sender_gender=sender_g,
        contact_gender=contact_g,
        messages=messages,
        cover_title=_clean_display_text(str(raw.get("cover_title", topic.title)))[:44],
        cover_subtitle=_clean_display_text(str(raw.get("cover_subtitle", "Le twist final retourne tout")))[:56],
        tiktok_description=_clean_display_text(str(raw.get("tiktok_description", "Qui a tort : LUI ou ELLE ? Dis-le en commentaire !"))),
        hashtags=hashtags,
        story_question=_clean_display_text(str(raw.get("story_question", "Qui a tort dans cette histoire ?"))),
        story_option_a=_clean_display_text(str(raw.get("story_option_a", "LUI")))[:26],
        story_option_b=_clean_display_text(str(raw.get("story_option_b", "ELLE")))[:26],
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
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _render_midnight_backdrop(out_path: Path) -> Path:
    """Create a rich dark moody midnight cinema backdrop when no HD stock clips are available."""
    img = Image.new("RGB", (TARGET_WIDTH, TARGET_HEIGHT), (9, 12, 22))
    draw = ImageDraw.Draw(img, "RGBA")
    rng = random.Random(42)
    for y in range(0, TARGET_HEIGHT, 4):
        frac = y / TARGET_HEIGHT
        r = int(12 + 24 * frac)
        g = int(14 + 14 * math.sin(frac * math.pi))
        b = int(34 + 28 * (1.0 - frac))
        draw.rectangle((0, y, TARGET_WIDTH, y + 4), fill=(r, g, b, 255))
    for _ in range(34):
        cx = rng.randint(40, TARGET_WIDTH - 40)
        cy = rng.randint(60, TARGET_HEIGHT - 60)
        rad = rng.randint(36, 150)
        color = rng.choice([(255, 45, 85, 34), (40, 120, 255, 32), (255, 175, 50, 24), (80, 220, 230, 20)])
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=color)
    img.save(out_path, format="PNG")
    return out_path


def _fetch_action_bg_clips(work_dir: Path, count: int = 4) -> list[Path]:
    """Fetch up to `count` unique moving HD drama clips via Coverr (x-api-key) / Pixabay / Pexels."""
    clips: list[Path] = []
    used_stock_ids: set[str] = set()
    disabled_providers: set[str] = set()
    error_counts: dict[str, int] = {}

    for idx, (primary_q, fallback_q) in enumerate(_SMS_BG_QUERIES):
        if len(clips) >= count:
            break
        dst = work_dir / f"bg_clip_{idx}.mp4"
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

    logger.info("Fonds vidéo HD SMS chargés : %d clip(s) en mouvement.", len(clips))
    return clips


def _render_sms_frame(
    script: SmsDramaScript,
    shown_messages: Sequence[SmsMessage],
    is_typing: bool = False,
    show_cta: bool = False,
    highlight_last_twist: bool = False,
) -> Image.Image:
    """Render a floating RGBA iOS SMS overlay over live moving HD footage (no giant opaque card)."""
    canvas = Image.new("RGBA", (TARGET_WIDTH, TARGET_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas, "RGBA")

    head_font = _load_font(_HEAD_FONT_CANDIDATES, 44)
    pill_font = _load_font(_HEAD_FONT_CANDIDATES, 26)
    name_font = _load_font(_BODY_FONT_CANDIDATES, 34)
    status_font = _load_font(_REG_FONT_CANDIDATES, 22)
    msg_font = _load_font(_BODY_FONT_CANDIDATES, 38)
    twist_font = _load_font(_HEAD_FONT_CANDIDATES, 22)
    small_font = _load_font(_REG_FONT_CANDIDATES, 21)
    cta_font = _load_font(_HEAD_FONT_CANDIDATES, 34)

    # Top subtle readability gradient (y=0..330) — leaves 75%+ of the moving video crystal clear
    for y in range(0, 330, 3):
        alpha = int(195 * (1.0 - y / 330.0) ** 1.35)
        draw.rectangle((0, y, TARGET_WIDTH, y + 3), fill=(6, 8, 14, alpha))

    # Top crimson alert pill + bold white hook banner (y=82..198)
    pill_w, pill_h = 250, 44
    pill_x, pill_y = 56, 82
    draw.rounded_rectangle((pill_x + 3, pill_y + 4, pill_x + pill_w + 3, pill_y + pill_h + 4), radius=22, fill=(0, 0, 0, 140))
    draw.rounded_rectangle((pill_x, pill_y, pill_x + pill_w, pill_y + pill_h), radius=22, fill=(255, 45, 85, 250))
    draw.text((pill_x + pill_w // 2, pill_y + pill_h // 2), "ALERTE SMS", font=pill_font, fill=(255, 255, 255, 255), anchor="mm")

    banner_lines = _wrap_pixel_text(draw, script.hook_banner, head_font, 920)[:2]
    by = 140
    for line in banner_lines:
        for ox, oy in ((-3, -3), (3, -3), (-3, 3), (3, 3), (0, 4)):
            draw.text((56 + ox, by + oy), line, font=head_font, fill=(0, 0, 0, 225))
        draw.text((56, by), line, font=head_font, fill=(255, 255, 255, 255))
        by += 48

    # Compact frosted contact pill (x=56..926, y=230..316)
    cx0, cy0, cx1, cy1 = 56, 230, 926, 316
    draw.rounded_rectangle((cx0 + 4, cy0 + 5, cx1 + 4, cy1 + 5), radius=32, fill=(0, 0, 0, 110))
    draw.rounded_rectangle(
        (cx0, cy0, cx1, cy1),
        radius=32,
        fill=(16, 18, 28, 200),
        outline=(255, 255, 255, 65),
        width=2,
    )
    av_r = 28
    av_cx, av_cy = cx0 + 46, (cy0 + cy1) // 2
    draw.ellipse((av_cx - av_r, av_cy - av_r, av_cx + av_r, av_cy + av_r), fill=(*script.avatar_color, 255))
    draw.text((av_cx, av_cy), script.contact_initials, font=pill_font, fill=(255, 255, 255, 255), anchor="mm")
    draw.text((av_cx + 46, av_cy - 12), script.contact_name, font=name_font, fill=(255, 255, 255, 255), anchor="lm")
    status_label = "Ecrit..." if is_typing else "En ligne"
    status_col = (255, 215, 0, 255) if is_typing else (72, 219, 128, 255)
    draw.ellipse((av_cx + 46, av_cy + 12, av_cx + 60, av_cy + 26), fill=status_col)
    draw.text((av_cx + 70, av_cy + 19), status_label, font=status_font, fill=(220, 224, 238, 240), anchor="lm")
    last_time = shown_messages[-1].time_label if shown_messages else "23:14"
    draw.text((cx1 - 30, av_cy), last_time, font=status_font, fill=(195, 202, 220, 230), anchor="rm")

    # Floating iOS message bubbles (max last 4 visible items so live action video breathes!)
    vp_top = 344
    vp_max_h = 940
    inner_left = 56
    inner_right = 926
    max_bubble_text_w = 590
    pad_x, pad_y = 28, 20
    line_h = 46
    gap_y = 22

    rendered_items: list[tuple[str, list[str], int, int, bool]] = []
    total_msgs = len(shown_messages)
    for idx_m, msg in enumerate(shown_messages):
        lines = _wrap_pixel_text(draw, msg.text, msg_font, max_bubble_text_w)
        tw = max((draw.textbbox((0, 0), ln, font=msg_font)[2] for ln in lines), default=80)
        bw = min(inner_right - inner_left - 64, tw + pad_x * 2)
        bh = len(lines) * line_h + pad_y * 2
        is_twist_item = bool(highlight_last_twist and not is_typing and idx_m == total_msgs - 1)
        rendered_items.append((msg.speaker, lines, bw, bh, is_twist_item))

    if is_typing:
        rendered_items.append(("typing", ["•  •  •"], 154, 72, False))

    # Keep at most the last 4 bubbles and fit comfortably within vp_max_h
    visible: list[tuple[str, list[str], int, int, bool]] = []
    total_h = 0
    for item in reversed(rendered_items[-4:]):
        item_h = item[3] + gap_y
        if visible and total_h + item_h > vp_max_h:
            break
        visible.append(item)
        total_h += item_h
    visible.reverse()

    cursor_y = vp_top + 18
    for idx_v, (spk, lines, bw, bh, is_twist_item) in enumerate(visible):
        if spk == "typing":
            bx0, bx1 = inner_left, inner_left + bw
            draw.rounded_rectangle((bx0 + 5, cursor_y + 7, bx1 + 5, cursor_y + bh + 7), radius=30, fill=(0, 0, 0, 125))
            draw.rounded_rectangle(
                (bx0, cursor_y, bx1, cursor_y + bh),
                radius=30,
                fill=(20, 22, 34, 240),
                outline=(255, 255, 255, 90),
                width=2,
            )
            draw.text(((bx0 + bx1) // 2, cursor_y + bh // 2), "• • •", font=name_font, fill=(255, 255, 255, 255), anchor="mm")
        elif spk == "me":
            bx0, bx1 = inner_right - bw, inner_right
            draw.rounded_rectangle((bx0 + 5, cursor_y + 7, bx1 + 5, cursor_y + bh + 7), radius=30, fill=(0, 0, 0, 130))
            if is_twist_item:
                draw.rounded_rectangle(
                    (bx0 - 6, cursor_y - 6, bx1 + 6, cursor_y + bh + 6),
                    radius=34,
                    outline=(255, 215, 0, 255),
                    width=4,
                )
            draw.rounded_rectangle(
                (bx0, cursor_y, bx1, cursor_y + bh),
                radius=30,
                fill=(10, 132, 255, 248),
                outline=(255, 45, 85, 255) if is_twist_item else (140, 200, 255, 110),
                width=5 if is_twist_item else 2,
            )
            ty = cursor_y + pad_y
            for ln in lines:
                draw.text((bx0 + pad_x, ty), ln, font=msg_font, fill=(255, 255, 255, 255))
                ty += line_h
            if is_twist_item:
                draw.rounded_rectangle((bx0 + 18, cursor_y - 20, bx0 + 150, cursor_y + 12), radius=14, fill=(255, 45, 85, 255))
                draw.text((bx0 + 84, cursor_y - 4), "TWIST !", font=twist_font, fill=(255, 255, 255, 255), anchor="mm")
            elif idx_v == len(visible) - 1 and not is_typing:
                draw.text((bx1 - 6, cursor_y + bh + 12), "Lu", font=small_font, fill=(235, 240, 255, 225), anchor="rm")
        else:
            bx0, bx1 = inner_left, inner_left + bw
            draw.rounded_rectangle((bx0 + 5, cursor_y + 7, bx1 + 5, cursor_y + bh + 7), radius=30, fill=(0, 0, 0, 130))
            if is_twist_item:
                draw.rounded_rectangle(
                    (bx0 - 6, cursor_y - 6, bx1 + 6, cursor_y + bh + 6),
                    radius=34,
                    outline=(255, 215, 0, 255),
                    width=4,
                )
            draw.rounded_rectangle(
                (bx0, cursor_y, bx1, cursor_y + bh),
                radius=30,
                fill=(20, 22, 34, 240),
                outline=(255, 45, 85, 255) if is_twist_item else (255, 255, 255, 85),
                width=5 if is_twist_item else 2,
            )
            ty = cursor_y + pad_y
            for ln in lines:
                draw.text((bx0 + pad_x, ty), ln, font=msg_font, fill=(255, 255, 255, 255))
                ty += line_h
            if is_twist_item:
                draw.rounded_rectangle((bx1 - 150, cursor_y - 20, bx1 - 18, cursor_y + 12), radius=14, fill=(255, 45, 85, 255))
                draw.text((bx1 - 84, cursor_y - 4), "TWIST !", font=twist_font, fill=(255, 255, 255, 255), anchor="mm")
        cursor_y += bh + gap_y

    # Bold polarizing gold CTA pill on closing state
    if show_cta:
        cta_x0, cta_y0, cta_x1, cta_y1 = 76, 1370, 906, 1458
        draw.rounded_rectangle((cta_x0 + 4, cta_y0 + 6, cta_x1 + 4, cta_y1 + 6), radius=30, fill=(0, 0, 0, 155))
        draw.rounded_rectangle(
            (cta_x0, cta_y0, cta_x1, cta_y1),
            radius=30,
            fill=(255, 215, 0, 255),
            outline=(12, 14, 20, 255),
            width=4,
        )
        draw.text(
            ((cta_x0 + cta_x1) // 2, (cta_y0 + cta_y1) // 2),
            "QUI A TORT ? COMMENTE !",
            font=cta_font,
            fill=(12, 14, 20, 255),
            anchor="mm",
        )

    return canvas


def _sms_voice_for_role(speaker: str, script: SmsDramaScript) -> tuple[str, str, str, str]:
    gender = script.sender_gender if speaker == "me" else script.contact_gender
    if script.sender_gender == script.contact_gender:
        if speaker == "me":
            return ("fr-FR-RemyMultilingualNeural", "+20%", "+8Hz", "fr-CA-AntoineNeural")
        return ("fr-FR-HenriNeural", "+14%", "-18Hz", "fr-BE-GerardNeural")
    if gender == "female":
        return ("fr-FR-DeniseNeural", "+22%", "+6Hz", "fr-FR-VivienneMultilingualNeural")
    return ("fr-FR-RemyMultilingualNeural", "+20%", "-6Hz", "fr-FR-HenriNeural")


def _extract_preview_bg_frame(clip_path: Path, out_png: Path) -> bool:
    """Extract a crisp 1080x1920 still frame from a real HD background clip for covers & Story cards."""
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", "0.5", "-i", str(clip_path),
                "-frames:v", "1",
                "-vf", f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase,crop={TARGET_WIDTH}:{TARGET_HEIGHT}",
                str(out_png),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return out_png.exists() and out_png.stat().st_size > 10_000
    except subprocess.CalledProcessError:
        return False


def build_sms_video(
    script: SmsDramaScript,
    output_mp4: Path,
    work_dir: Path,
    bg_video_path: Path | None = None,
) -> tuple[Path, float, Path]:
    """Assemble a punchy 18-24s 1080x1920 SMS Drama MP4 with moving HD cuts, shake, booms, and 128 BPM beat."""
    work_dir.mkdir(parents=True, exist_ok=True)
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    frames_dir = work_dir / "frames"
    audio_dir = work_dir / "audio"
    frames_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)

    sfx_received = _write_sms_sfx_wav("received", audio_dir / "sfx_received.wav")
    sfx_sent = _write_sms_sfx_wav("sent", audio_dir / "sfx_sent.wav")
    sfx_typing = _write_sms_sfx_wav("typing", audio_dir / "sfx_typing.wav")
    sfx_boom = _write_sms_sfx_wav("boom", audio_dir / "sfx_boom.wav")

    twist_idx = max(1, len(script.messages) - 2)
    twist_time_sec = 10.0

    # Timeline events: (overlay_png, duration_sec) and audio placements: (wav_or_mp3, start_sec, volume)
    frame_events: list[tuple[Path, float]] = []
    audio_events: list[tuple[Path, float, float]] = [(sfx_boom, 0.0, 0.72)]
    cursor = 0.0
    shown: list[SmsMessage] = []

    for i, msg in enumerate(script.messages):
        if i > 0 and msg.speaker == "them":
            typing_png = frames_dir / f"sms_{i:02d}_typing.png"
            _render_sms_frame(script, shown, is_typing=True, show_cta=False).save(typing_png, format="PNG")
            typing_dur = 0.20
            frame_events.append((typing_png, typing_dur))
            audio_events.append((sfx_typing, cursor + 0.02, 0.55))
            cursor += typing_dur

        shown.append(msg)
        is_twist = i == twist_idx
        if is_twist:
            twist_time_sec = cursor
            audio_events.append((sfx_boom, cursor, 0.85))

        voice, rate, pitch, fallback_voice = _sms_voice_for_role(msg.speaker, script)
        line_mp3 = audio_dir / f"msg_{i:02d}_{msg.speaker}.mp3"
        v_dur, _ = synthesize_voiceover(
            text=msg.text,
            output_path=line_mp3,
            voice=voice,
            fallback_voice=fallback_voice,
            rate=rate,
            pitch=pitch,
            max_retries=2,
            min_pacing_sec=0.0,
            max_pacing_sec=999.0,
            target_pacing_sec=2.0,
        )
        msg_png = frames_dir / f"sms_{i:02d}_msg.png"
        _render_sms_frame(
            script,
            shown,
            is_typing=False,
            show_cta=False,
            highlight_last_twist=is_twist,
        ).save(msg_png, format="PNG")
        event_dur = max(0.68, round(v_dur + 0.06, 3))
        frame_events.append((msg_png, event_dur))
        audio_events.append((sfx_sent if msg.speaker == "me" else sfx_received, cursor, 0.52))
        audio_events.append((line_mp3, cursor + 0.03, 1.0))
        cursor += event_dur

    # Snappy closing CTA frame (no artificial padding to 30s!)
    cta_mp3 = audio_dir / "cta_host.mp3"
    cta_text = "Qui a tort ? Dis-le en commentaire !"
    cta_dur, _ = synthesize_voiceover(
        text=cta_text,
        output_path=cta_mp3,
        voice="fr-FR-HenriNeural",
        fallback_voice="fr-BE-GerardNeural",
        rate="+20%",
        pitch="-4Hz",
        max_retries=2,
        min_pacing_sec=0.0,
        max_pacing_sec=999.0,
        target_pacing_sec=2.0,
    )
    cta_png = frames_dir / "sms_99_cta.png"
    _render_sms_frame(script, shown, is_typing=False, show_cta=True, highlight_last_twist=False).save(cta_png, format="PNG")
    final_hold = max(1.6, round(cta_dur + 0.25, 3))
    if cursor + final_hold < 16.5:
        final_hold = round(16.5 - cursor, 3)
    frame_events.append((cta_png, final_hold))
    audio_events.append((sfx_received, cursor, 0.48))
    audio_events.append((cta_mp3, cursor + 0.06, 1.0))
    total_dur = round(cursor + final_hold, 3)

    # Fetch up to 4 real moving HD drama clips (Coverr x-api-key + Pixabay/Pexels fallbacks)
    if bg_video_path is not None and bg_video_path.exists():
        bg_clips = [bg_video_path]
    else:
        bg_clips = _fetch_action_bg_clips(work_dir, count=4)

    # Save opaque preview frame (hook messages over real HD frame or midnight fallback) for cover & Story Quiz
    backdrop_png = _render_midnight_backdrop(work_dir / "midnight_bg.png")
    preview_base_png = backdrop_png
    if bg_clips:
        extracted = work_dir / "cover_clip_frame.png"
        if _extract_preview_bg_frame(bg_clips[0], extracted):
            preview_base_png = extracted
    preview_bg = work_dir / "preview_bg.png"
    with Image.open(preview_base_png).convert("RGBA") as base_img:
        hook_overlay = _render_sms_frame(script, script.messages[:2], is_typing=False, show_cta=False)
        composed = Image.alpha_composite(base_img, hook_overlay).convert("RGB")
        composed.save(preview_bg, format="PNG")

    # Build FFmpeg concat file for overlay frames (repeat last frame once per FFmpeg concat spec)
    concat_txt = work_dir / "overlay_concat.txt"
    lines = []
    for png_path, dur in frame_events:
        safe = str(png_path.resolve()).replace("'", r"\'")
        lines.append(f"file '{safe}'")
        lines.append(f"duration {dur:.4f}")
    last_safe = str(frame_events[-1][0].resolve()).replace("'", r"\'")
    lines.append(f"file '{last_safe}'")
    concat_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Mix dialogue + booms + pop SFX + 128 BPM fast_tension beat normalized to -14 LUFS
    bgm_wav = work_dir / "bgm_sms_fast.wav"
    generate_suspense_bed(total_dur + 0.5, bgm_wav, seed=abs(hash(output_mp4.stem)) % 100_000, mood="fast_tension")

    mix_cmd: list[str] = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(bgm_wav)]
    filter_parts: list[str] = [f"[0:a]aresample=48000,volume={BGM_VOLUME * 1.05:.3f}[m0]"]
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
    master_wav = work_dir / "sms_master_audio.wav"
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
        logger.error("Erreur FFmpeg mix audio SMS : %s", (exc.stderr or "")[-800:])
        raise

    # Final H.264 1080x1920 30fps composite: multi-clip moving HD cuts + floating bubbles + hook/twist shake + crimson progress bar
    cmd: list[str] = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    vf_parts: list[str] = []
    if bg_clips:
        for cp in bg_clips:
            cmd.extend(["-stream_loop", "-1", "-i", str(cp)])
        ov_idx = len(bg_clips)
        audio_idx = ov_idx + 1
        seg_dur = round(total_dur / len(bg_clips) + 0.12, 3)
        for k in range(len(bg_clips)):
            vf_parts.append(
                f"[{k}:v]trim=duration={seg_dur:.3f},setpts=PTS-STARTPTS,"
                f"scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase,"
                f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},fps={TARGET_FPS},"
                f"eq=brightness=-0.08:contrast=1.10:saturation=1.16,setsar=1,format=rgba[c{k}]"
            )
        if len(bg_clips) > 1:
            concat_in = "".join(f"[c{k}]" for k in range(len(bg_clips)))
            vf_parts.append(f"{concat_in}concat=n={len(bg_clips)}:v=1:a=0[bg]")
        else:
            vf_parts.append("[c0]null[bg]")
    else:
        cmd.extend(["-loop", "1", "-i", str(backdrop_png)])
        ov_idx = 1
        audio_idx = 2
        vf_parts.append(
            f"[0:v]scale=1240:2204,crop={TARGET_WIDTH}:{TARGET_HEIGHT}:"
            f"x='80+45*sin(t*0.9)':y='142+55*cos(t*0.7)',fps={TARGET_FPS},format=rgba[bg]"
        )

    cmd.extend(["-f", "concat", "-safe", "0", "-i", str(concat_txt), "-i", str(master_wav)])

    twist_s = max(1.0, twist_time_sec)
    twist_e = twist_s + 0.26
    vf_parts.extend(
        [
            f"[{ov_idx}:v]fps={TARGET_FPS},format=rgba[ov]",
            "[bg][ov]overlay=0:0:shortest=1[comp0]",
            (
                f"[comp0]scale=1112:1976,crop={TARGET_WIDTH}:{TARGET_HEIGHT}:"
                f"x='16+if(gt(between(t,0,0.22)+between(t,{twist_s:.3f},{twist_e:.3f}),0),14*sin(t*95),0)':"
                f"y='28+if(gt(between(t,0,0.22)+between(t,{twist_s:.3f},{twist_e:.3f}),0),14*cos(t*115),0)'[comp]"
            ),
            f"color=c=0xFF2D55:s={TARGET_WIDTH}x10:r={TARGET_FPS}:d={total_dur:.3f},format=rgba,colorchannelmixer=aa=0.95[pbar]",
            f"[comp][pbar]overlay=x='-w+(w*min(t/{total_dur:.3f},1))':y=0:shortest=1,format=yuv420p[vout]",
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
        "Assemblage vidéo SMS Drama rapide (%d messages, %d clips HD, %.1fs, twist=%.1fs)...",
        len(script.messages),
        len(bg_clips),
        total_dur,
        twist_s,
    )
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        logger.error("Erreur FFmpeg rendu vidéo SMS : %s", (exc.stderr or "")[-800:])
        raise
    return output_mp4, total_dur, preview_bg
