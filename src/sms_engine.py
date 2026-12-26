"""Native 0-GPU iOS SMS / iMessage Drama video engine (multi-voice + typing ••• + pop SFX + twist)."""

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
    COVERR_API_KEY,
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
    (225, 65, 95),
    (52, 130, 245),
    (145, 85, 240),
    (24, 170, 145),
    (235, 125, 45),
)


@dataclass
class SmsMessage:
    """Single text bubble in an iMessage-style drama conversation."""

    speaker: str  # "them" | "me"
    text: str
    time_label: str = "23:14"


@dataclass
class SmsDramaScript:
    """Complete script for a 0-GPU iOS SMS Drama viral TikTok."""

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
    """Generate crisp pure-Python procedural iOS SMS sound effects (received / sent / typing)."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    if kind == "received":
        dur = 0.22
        total = int(sample_rate * dur)
        samples: list[int] = []
        for i in range(total):
            t = i / sample_rate
            if t < 0.085:
                env = math.sin(math.pi * min(1.0, t / 0.008)) * math.exp(-t * 18.0)
                val = 0.65 * math.sin(2.0 * math.pi * 880.0 * t) + 0.22 * math.sin(2.0 * math.pi * 1760.0 * t)
            else:
                dt = t - 0.085
                env = math.sin(math.pi * min(1.0, dt / 0.008)) * math.exp(-dt * 16.0)
                val = 0.72 * math.sin(2.0 * math.pi * 1320.0 * dt) + 0.25 * math.sin(2.0 * math.pi * 2640.0 * dt)
            samples.append(max(-32767, min(32767, int(val * env * 22000))))
    elif kind == "sent":
        dur = 0.13
        total = int(sample_rate * dur)
        samples = []
        for i in range(total):
            t = i / sample_rate
            frac = t / dur
            freq = 480.0 + 480.0 * (frac ** 0.7)
            env = math.sin(math.pi * frac) ** 0.75
            val = math.sin(2.0 * math.pi * freq * t)
            samples.append(max(-32767, min(32767, int(val * env * 14000))))
    else:  # typing subtle double tap
        dur = 0.14
        total = int(sample_rate * dur)
        samples = []
        for i in range(total):
            t = i / sample_rate
            hit1 = math.exp(-((t - 0.015) ** 2) / 0.00004)
            hit2 = math.exp(-((t - 0.085) ** 2) / 0.00004)
            val = (hit1 * math.sin(2.0 * math.pi * 620.0 * t) + hit2 * math.sin(2.0 * math.pi * 700.0 * t))
            samples.append(max(-32767, min(32767, int(val * 7000))))

    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return out_wav


def _fallback_sms_script(topic: Topic) -> SmsDramaScript:
    msgs = [
        SmsMessage("them", "Pourquoi tu as changé le code de ton téléphone hier soir ?", "23:41"),
        SmsMessage("me", "J'ai rien changé du tout... tu parles de quoi ?", "23:41"),
        SmsMessage("them", "Arrête de mentir. Une notif est apparue pendant que tu dormais.", "23:42"),
        SmsMessage("me", "Attends... c'était qui ?", "23:42"),
        SmsMessage("them", "Juste un prénom. Lucas. Avec un cœur rouge.", "23:42"),
        SmsMessage("me", "C'est mon cousin... tu me fais vraiment zéro confiance ?", "23:43"),
        SmsMessage("them", "Ton cousin t'écrit 'supprime vite avant qu'il rentre' ?", "23:43"),
        SmsMessage("me", "... Ok. Tu veux la vérité ?", "23:44"),
        SmsMessage("them", "Vas-y. Dis-la moi en face.", "23:44"),
        SmsMessage("me", "Il préparait ta fête surprise pour tes 30 ans. Regarde le salon.", "23:45"),
        SmsMessage("them", "Attends... ne me dis pas que j'ai tout gâché...", "23:45"),
    ]
    return SmsDramaScript(
        topic=topic,
        contact_name="Camille",
        contact_initials="CA",
        avatar_color=_AVATAR_PALETTE[0],
        hook_banner="ELLE A LU SON TELEPHONE A 23H41",
        sender_gender="male",
        contact_gender="female",
        messages=msgs,
        cover_title="ELLE A LU SON TELEPHONE",
        cover_subtitle="Le dernier message retourne tout",
        tiktok_description="Il a changé son code et elle a craqué... Lis jusqu'au dernier SMS ! Qui a tort : LUI ou ELLE ? Dis-le en commentaire.",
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
    """Generate a hyper-engaging French iOS SMS drama script using Gemini 3.5 Flash-lite."""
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
Tu es le meilleur scénariste TikTok France de **conversations SMS / iMessage dramatiques** (100K à 2M de vues).
Écris une conversation SMS **ultra-réaliste, tendue et addictif** en français inspirée de : "{topic.title}".
{avoid_block}
{optimization_block}

RÈGLES STRICTES :
- Choisis un scénario vécu qui fait DÉBATTRE en commentaires : trahison de couple, secret découvert sur le téléphone, mensonge du meilleur ami, veille de mariage, sacrifice caché d'un parent, ou mauvais numéro choc.
- **10 à 12 messages courts** (chaque message = 6 à 18 mots maximum, vrai langage SMS français naturel, **ZÉRO emoji**).
- **Message 1 (`them`)** : ACCROCHE CHOC IMMÉDIATE dès la 1re seconde (JAMAIS "Salut ça va ?").
- Alterne naturellement `them` (contact en gris à gauche) et `me` (en bleu à droite).
- **Messages 9 à 12** : **TWIST BRUTAL** qui retourne la situation et force tout le monde à commenter ("Qui a tort ?").
- `sender_gender` et `contact_gender` : `"male"` ou `"female"` (privilégie un duo mixte `"male"` / `"female"` pour 2 voix très contrastées !).
- `hook_banner` : titre choc court (4 à 7 mots, MAJUSCULES, sans emoji).
- `contact_name` : prénom français réaliste (ex: Clara, Inès, Thomas, Karim, Sofia, Julie, Maxime).

RÉPONDS STRICTEMENT EN JSON VALIDE :
{{
  "contact_name": "Clara",
  "hook_banner": "IL A OUBLIE SON TELEPHONE DEVERROUILLE",
  "sender_gender": "male",
  "contact_gender": "female",
  "messages": [
    {{"speaker": "them", "text": "...", "time_label": "23:14"}},
    {{"speaker": "me", "text": "...", "time_label": "23:14"}}
  ],
  "cover_title": "4 à 6 mots chocs",
  "cover_subtitle": "Sous-titre court de 5 à 8 mots",
  "tiktok_description": "Accroche courte + question clivante qui force le commentaire (ex: Qui a tort : LUI ou ELLE ?)",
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
            is_retryable=is_retryable_api_error,
        )
        raw = _parse_json_lenient(getattr(resp, "text", "") or "")
    except Exception as exc:
        logger.warning("Fallback SMS script suite à erreur Gemini : %s", exc)
        return _fallback_sms_script(topic)

    raw_msgs = raw.get("messages") if isinstance(raw.get("messages"), list) else []
    messages: list[SmsMessage] = []
    for i, item in enumerate(raw_msgs[:14]):
        if not isinstance(item, dict):
            continue
        spk = str(item.get("speaker", "them")).strip().lower()
        spk = "me" if spk in ("me", "moi", "sender", "blue") else "them"
        txt = _clean_display_text(str(item.get("text", "")))
        if not txt:
            continue
        tlbl = _clean_display_text(str(item.get("time_label", ""))) or f"23:{14 + i // 2:02d}"
        messages.append(SmsMessage(speaker=spk, text=txt, time_label=tlbl))

    if len(messages) < 8:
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
        hook_banner=_clean_display_text(str(raw.get("hook_banner", "LIS JUSQU'AU DERNIER SMS"))).upper()[:48],
        sender_gender=sender_g,
        contact_gender=contact_g,
        messages=messages,
        cover_title=_clean_display_text(str(raw.get("cover_title", topic.title)))[:46],
        cover_subtitle=_clean_display_text(str(raw.get("cover_subtitle", "Le dernier message retourne tout")))[:60],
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
    """Create a rich dark moody midnight cinema backdrop when no Coverr HD clip is available."""
    img = Image.new("RGB", (TARGET_WIDTH, TARGET_HEIGHT), (9, 12, 22))
    draw = ImageDraw.Draw(img, "RGBA")
    rng = random.Random(42)
    # Soft atmospheric vertical gradient
    for y in range(0, TARGET_HEIGHT, 4):
        frac = y / TARGET_HEIGHT
        r = int(8 + 14 * frac)
        g = int(12 + 12 * math.sin(frac * math.pi))
        b = int(28 + 20 * (1.0 - frac))
        draw.rectangle((0, y, TARGET_WIDTH, y + 4), fill=(r, g, b, 255))
    # Subtle bokeh city lights
    for _ in range(28):
        cx = rng.randint(40, TARGET_WIDTH - 40)
        cy = rng.randint(60, TARGET_HEIGHT - 60)
        rad = rng.randint(28, 120)
        color = rng.choice([(40, 120, 255, 22), (255, 170, 60, 18), (220, 60, 110, 16), (80, 210, 220, 15)])
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=color)
    img.save(out_path, format="PNG")
    return out_path


def _try_fetch_coverr_backdrop(work_dir: Path) -> Path | None:
    """Best-effort fetch of a dark atmospheric vertical Coverr HD clip for the SMS background."""
    if not COVERR_API_KEY:
        return None
    try:
        import requests

        resp = requests.get(
            "https://api.coverr.co/videos",
            params={"query": "rain night city", "page_size": 5},
            headers={"Authorization": f"Bearer {COVERR_API_KEY}"},
            timeout=15,
        )
        if resp.status_code != 200:
            return None
        hits = resp.json().get("hits") or []
        for hit in hits:
            urls = hit.get("urls") or {}
            mp4_url = str(urls.get("mp4_preview") or urls.get("mp4") or "").strip()
            if not mp4_url:
                continue
            vr = requests.get(mp4_url, timeout=25)
            if vr.status_code == 200 and len(vr.content) > 100_000:
                dst = work_dir / "sms_bg_coverr.mp4"
                dst.write_bytes(vr.content)
                return dst
    except Exception as exc:
        logger.debug("Coverr indisponible pour fond SMS (%s) ; utilisation du fond cinématique.", type(exc).__name__)
    return None


def _render_sms_frame(
    script: SmsDramaScript,
    shown_messages: Sequence[SmsMessage],
    is_typing: bool = False,
    show_cta: bool = False,
) -> Image.Image:
    """Render one crisp 1080x1920 RGBA glassmorphic iOS iMessage overlay inside TikTok safe zones."""
    canvas = Image.new("RGBA", (TARGET_WIDTH, TARGET_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas, "RGBA")

    head_font = _load_font(_HEAD_FONT_CANDIDATES, 42)
    pill_font = _load_font(_HEAD_FONT_CANDIDATES, 26)
    name_font = _load_font(_BODY_FONT_CANDIDATES, 36)
    status_font = _load_font(_REG_FONT_CANDIDATES, 24)
    msg_font = _load_font(_BODY_FONT_CANDIDATES, 34)
    small_font = _load_font(_REG_FONT_CANDIDATES, 21)
    cta_font = _load_font(_HEAD_FONT_CANDIDATES, 34)

    # Top hook banner (safe zone y=88..215)
    pill_w, pill_h = 260, 44
    pill_x = 56
    pill_y = 88
    draw.rounded_rectangle((pill_x, pill_y, pill_x + pill_w, pill_y + pill_h), radius=22, fill=(255, 215, 0, 245))
    draw.text((pill_x + pill_w // 2, pill_y + pill_h // 2), "VELOX SMS", font=pill_font, fill=(12, 14, 20, 255), anchor="mm")

    banner_lines = _wrap_pixel_text(draw, script.hook_banner, head_font, 860)[:2]
    by = 148
    for line in banner_lines:
        draw.text((58, by + 2), line, font=head_font, fill=(0, 0, 0, 210))
        draw.text((56, by), line, font=head_font, fill=(255, 255, 255, 255))
        by += 48

    # Glassmorphic iOS phone card (leaves right icons & bottom TikTok caption unobstructed)
    card_x0, card_y0, card_x1, card_y1 = 56, 262, 926, 1485
    draw.rounded_rectangle((card_x0 - 4, card_y0 - 4, card_x1 + 4, card_y1 + 4), radius=46, fill=(255, 255, 255, 38))
    draw.rounded_rectangle((card_x0, card_y0, card_x1, card_y1), radius=44, fill=(16, 17, 24, 228))

    # iOS frosted header bar
    header_h = 114
    draw.rounded_rectangle((card_x0, card_y0, card_x1, card_y0 + header_h), radius=44, fill=(28, 29, 38, 245))
    draw.rectangle((card_x0, card_y0 + 50, card_x1, card_y0 + header_h), fill=(28, 29, 38, 245))
    draw.line((card_x0, card_y0 + header_h, card_x1, card_y0 + header_h), fill=(255, 255, 255, 32), width=2)

    av_r = 36
    av_cx, av_cy = card_x0 + 68, card_y0 + header_h // 2
    draw.ellipse((av_cx - av_r, av_cy - av_r, av_cx + av_r, av_cy + av_r), fill=(*script.avatar_color, 255))
    draw.text((av_cx, av_cy), script.contact_initials, font=name_font, fill=(255, 255, 255, 255), anchor="mm")

    draw.text((av_cx + 58, av_cy - 14), script.contact_name, font=name_font, fill=(255, 255, 255, 255), anchor="lm")
    status_label = "Ecrit..." if is_typing else "En ligne"
    status_col = (255, 215, 0, 255) if is_typing else (72, 219, 128, 255)
    draw.ellipse((av_cx + 58, av_cy + 14, av_cx + 72, av_cy + 28), fill=status_col)
    draw.text((av_cx + 82, av_cy + 21), status_label, font=status_font, fill=(205, 210, 224, 240), anchor="lm")

    # Right header timestamp
    last_time = shown_messages[-1].time_label if shown_messages else "23:14"
    draw.text((card_x1 - 36, av_cy), last_time, font=status_font, fill=(150, 156, 174, 220), anchor="rm")

    # Message viewport with auto-scroll from bottom
    vp_top = card_y0 + header_h + 24
    vp_bottom = card_y1 - (132 if show_cta else 34)
    inner_left = card_x0 + 28
    inner_right = card_x1 - 28
    max_bubble_text_w = 570
    pad_x, pad_y = 26, 18
    line_h = 42
    gap_y = 18

    rendered_items: list[tuple[str, list[str], int, int]] = []
    for msg in shown_messages:
        lines = _wrap_pixel_text(draw, msg.text, msg_font, max_bubble_text_w)
        tw = max((draw.textbbox((0, 0), ln, font=msg_font)[2] for ln in lines), default=80)
        bw = min(inner_right - inner_left - 70, tw + pad_x * 2)
        bh = len(lines) * line_h + pad_y * 2
        rendered_items.append((msg.speaker, lines, bw, bh))

    if is_typing:
        rendered_items.append(("typing", ["•  •  •"], 144, 66))

    # Select trailing bubbles that fit cleanly inside the viewport
    visible: list[tuple[str, list[str], int, int]] = []
    total_h = 0
    for item in reversed(rendered_items):
        item_h = item[3] + gap_y
        if visible and total_h + item_h > (vp_bottom - vp_top):
            break
        visible.append(item)
        total_h += item_h
    visible.reverse()

    cursor_y = vp_top
    if total_h < (vp_bottom - vp_top) and len(visible) >= 4:
        cursor_y = vp_bottom - total_h

    for idx_v, (spk, lines, bw, bh) in enumerate(visible):
        if spk == "typing":
            bx0, bx1 = inner_left, inner_left + bw
            draw.rounded_rectangle((bx0, cursor_y, bx1, cursor_y + bh), radius=28, fill=(48, 50, 62, 245))
            draw.text(((bx0 + bx1) // 2, cursor_y + bh // 2), "• • •", font=name_font, fill=(220, 224, 238, 255), anchor="mm")
        elif spk == "me":
            bx0, bx1 = inner_right - bw, inner_right
            draw.rounded_rectangle((bx0, cursor_y, bx1, cursor_y + bh), radius=28, fill=(10, 132, 255, 250))
            ty = cursor_y + pad_y
            for ln in lines:
                draw.text((bx0 + pad_x, ty), ln, font=msg_font, fill=(255, 255, 255, 255))
                ty += line_h
            if idx_v == len(visible) - 1 and not is_typing:
                draw.text((bx1 - 6, cursor_y + bh + 12), "Lu", font=small_font, fill=(165, 175, 198, 220), anchor="rm")
        else:
            bx0, bx1 = inner_left, inner_left + bw
            draw.rounded_rectangle((bx0, cursor_y, bx1, cursor_y + bh), radius=28, fill=(44, 46, 58, 245))
            ty = cursor_y + pad_y
            for ln in lines:
                draw.text((bx0 + pad_x, ty), ln, font=msg_font, fill=(245, 247, 252, 255))
                ty += line_h
        cursor_y += bh + gap_y

    # Bottom polarizing debate CTA bar inside phone card on final state
    if show_cta:
        cta_y0 = card_y1 - 110
        draw.rounded_rectangle((card_x0 + 24, cta_y0, card_x1 - 24, card_y1 - 24), radius=24, fill=(255, 215, 0, 250))
        draw.text(
            ((card_x0 + card_x1) // 2, (cta_y0 + card_y1 - 24) // 2),
            "QUI A TORT ? COMMENTE !",
            font=cta_font,
            fill=(14, 16, 24, 255),
            anchor="mm",
        )

    return canvas


def _sms_voice_for_role(speaker: str, script: SmsDramaScript) -> tuple[str, str, str, str]:
    gender = script.sender_gender if speaker == "me" else script.contact_gender
    if script.sender_gender == script.contact_gender:
        if speaker == "me":
            return ("fr-FR-RemyMultilingualNeural", "+7%", "+8Hz", "fr-CA-AntoineNeural")
        return ("fr-FR-HenriNeural", "-4%", "-20Hz", "fr-BE-GerardNeural")
    if gender == "female":
        return ("fr-FR-DeniseNeural", "+8%", "+6Hz", "fr-FR-VivienneMultilingualNeural")
    return ("fr-FR-RemyMultilingualNeural", "+6%", "-8Hz", "fr-FR-HenriNeural")


def build_sms_video(
    script: SmsDramaScript,
    output_mp4: Path,
    work_dir: Path,
    bg_video_path: Path | None = None,
) -> tuple[Path, float, Path]:
    """Assemble a complete 1080x1920 iOS SMS Drama MP4 with dual voices, SFX, and suspense BGM."""
    work_dir.mkdir(parents=True, exist_ok=True)
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    frames_dir = work_dir / "frames"
    audio_dir = work_dir / "audio"
    frames_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)

    sfx_received = _write_sms_sfx_wav("received", audio_dir / "sfx_received.wav")
    sfx_sent = _write_sms_sfx_wav("sent", audio_dir / "sfx_sent.wav")
    sfx_typing = _write_sms_sfx_wav("typing", audio_dir / "sfx_typing.wav")

    # Timeline events: (overlay_png, duration_sec) and audio placements: (wav_or_mp3, start_sec, volume)
    frame_events: list[tuple[Path, float]] = []
    audio_events: list[tuple[Path, float, float]] = []
    cursor = 0.0
    shown: list[SmsMessage] = []

    for i, msg in enumerate(script.messages):
        if i > 0 and msg.speaker == "them":
            typing_png = frames_dir / f"sms_{i:02d}_typing.png"
            _render_sms_frame(script, shown, is_typing=True, show_cta=False).save(typing_png, format="PNG")
            typing_dur = 0.55
            frame_events.append((typing_png, typing_dur))
            audio_events.append((sfx_typing, cursor + 0.04, 0.55))
            cursor += typing_dur

        shown.append(msg)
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
            target_pacing_sec=3.0,
        )
        msg_png = frames_dir / f"sms_{i:02d}_msg.png"
        _render_sms_frame(script, shown, is_typing=False, show_cta=False).save(msg_png, format="PNG")
        event_dur = max(1.0, round(v_dur + 0.22, 3))
        frame_events.append((msg_png, event_dur))
        audio_events.append((sfx_sent if msg.speaker == "me" else sfx_received, cursor, 0.52))
        audio_events.append((line_mp3, cursor + 0.06, 1.0))
        cursor += event_dur

    # Final polarizing debate CTA frame (guarantees >= 30.0s total duration)
    cta_mp3 = audio_dir / "cta_host.mp3"
    cta_text = f"{script.story_question} Dis-le en commentaire... et abonne-toi à Velox !"
    cta_dur, _ = synthesize_voiceover(
        text=cta_text,
        output_path=cta_mp3,
        voice="fr-FR-HenriNeural",
        fallback_voice="fr-BE-GerardNeural",
        rate="+5%",
        pitch="-6Hz",
        max_retries=2,
        min_pacing_sec=0.0,
        max_pacing_sec=999.0,
        target_pacing_sec=3.5,
    )
    cta_png = frames_dir / "sms_99_cta.png"
    _render_sms_frame(script, shown, is_typing=False, show_cta=True).save(cta_png, format="PNG")
    final_hold = max(2.8, cta_dur + 0.6)
    if cursor + final_hold < 30.5:
        final_hold = round(30.5 - cursor, 3)
    frame_events.append((cta_png, final_hold))
    audio_events.append((sfx_received, cursor, 0.45))
    audio_events.append((cta_mp3, cursor + 0.12, 1.0))
    total_dur = round(cursor + final_hold, 3)

    # Save opaque preview frame (hook Message 1 visible) for cover & Story Quiz cards
    backdrop_png = _render_midnight_backdrop(work_dir / "midnight_bg.png")
    preview_bg = work_dir / "preview_bg.png"
    with Image.open(backdrop_png).convert("RGBA") as base_img:
        hook_overlay = _render_sms_frame(script, script.messages[:2], is_typing=False, show_cta=False)
        composed = Image.alpha_composite(base_img, hook_overlay).convert("RGB")
        composed.save(preview_bg, format="PNG")

    # Optional Coverr HD video background
    active_bg_video = bg_video_path if (bg_video_path and bg_video_path.exists()) else _try_fetch_coverr_backdrop(work_dir)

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

    # Mix all dialogue voices + pop SFX + suspense bed into normalized -14 LUFS master WAV
    bgm_wav = work_dir / "bgm_sms.wav"
    generate_suspense_bed(total_dur + 0.5, bgm_wav, seed=abs(hash(output_mp4.stem)) % 100_000, mood="suspense")

    mix_cmd: list[str] = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(bgm_wav)]
    filter_parts: list[str] = [f"[0:a]aresample=48000,volume={BGM_VOLUME:.3f}[m0]"]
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
    subprocess.run(mix_cmd, check=True, capture_output=True, text=True)

    # Final H.264 1080x1920 30fps composite (dark blurred background + sharp SMS overlay + gold progress bar)
    cmd: list[str] = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if active_bg_video is not None:
        cmd.extend(["-stream_loop", "-1", "-i", str(active_bg_video)])
    else:
        cmd.extend(["-loop", "1", "-i", str(backdrop_png)])
    cmd.extend(["-f", "concat", "-safe", "0", "-i", str(concat_txt), "-i", str(master_wav)])

    vf_complex = (
        f"[0:v]scale={TARGET_WIDTH}:{TARGET_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={TARGET_WIDTH}:{TARGET_HEIGHT},boxblur=16:4,eq=brightness=-0.28:saturation=0.9,"
        f"fps={TARGET_FPS},format=rgba[bg];"
        f"[1:v]fps={TARGET_FPS},format=rgba[ov];"
        f"[bg][ov]overlay=0:0:shortest=1[comp];"
        f"color=c=0xFFD700:s={TARGET_WIDTH}x8:r={TARGET_FPS}:d={total_dur:.3f},"
        f"format=rgba,colorchannelmixer=aa=0.92[pbar];"
        f"[comp][pbar]overlay=x='-w+(w*min(t/{total_dur:.3f},1))':y=0:shortest=1,format=yuv420p[vout]"
    )
    cmd.extend(
        [
            "-filter_complex",
            vf_complex,
            "-map",
            "[vout]",
            "-map",
            "2:a:0",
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
    logger.info("Assemblage vidéo SMS Drama (%d messages, %.1fs)...", len(script.messages), total_dur)
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return output_mp4, total_dur, preview_bg
