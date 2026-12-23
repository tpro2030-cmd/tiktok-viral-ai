"""9:16 visual generation via Pollinations.ai (Flux), Wikimedia Commons fallback, and Pillow cover."""

from __future__ import annotations

import io
import logging
import random
import textwrap
import time
from pathlib import Path
from typing import Sequence
from urllib.parse import quote

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from src.config import FONTS_DIR, HTTP_HEADERS, POLLINATIONS_HEIGHT, TARGET_HEIGHT, TARGET_WIDTH
from src.scriptwriter import Scene
from src.topic_selector import Topic

logger = logging.getLogger(__name__)

BOLD_FONT_CANDIDATES = (
    str(FONTS_DIR / "Montserrat-Black.ttf"),
    "/usr/share/fonts/truetype/Montserrat-Black.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
)

ALLOWED_WIKIMEDIA_MIMES = {"image/jpeg", "image/png", "image/webp"}


def _load_bold_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for font_path in BOLD_FONT_CANDIDATES:
        if Path(font_path).exists():
            try:
                return ImageFont.truetype(font_path, size=size)
            except OSError:
                continue
    logger.warning("Police TrueType bold introuvable ; utilisation de la police par défaut.")
    return ImageFont.load_default()


def _fit_to_vertical(img: Image.Image) -> Image.Image:
    """Convert any image to RGB and center-crop/resize to exact 1080x1920."""
    rgb = img.convert("RGB")
    return ImageOps.fit(rgb, (TARGET_WIDTH, TARGET_HEIGHT), method=Image.Resampling.LANCZOS)


def _strip_bottom_watermark(img: Image.Image) -> Image.Image:
    """Slice off bottom 200px of a 1080x2120 image with ZERO zoom or resize."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w == TARGET_WIDTH and h >= TARGET_HEIGHT + 200:
        return rgb.crop((0, 0, TARGET_WIDTH, TARGET_HEIGHT))
    # Safe fallback if provider returns another resolution: trim bottom proportionally then fit
    cut_h = max(1, int(round(h * (TARGET_HEIGHT / POLLINATIONS_HEIGHT))))
    cropped = rgb.crop((0, 0, w, cut_h))
    return ImageOps.fit(cropped, (TARGET_WIDTH, TARGET_HEIGHT), method=Image.Resampling.LANCZOS)


def _apply_cinematic_grade(img: Image.Image) -> Image.Image:
    """Apply subtle dark cinematic contrast & vignette (useful for archival Wikimedia photos)."""
    graded = ImageEnhance.Contrast(img).enhance(1.18)
    graded = ImageEnhance.Color(graded).enhance(0.82)
    graded = ImageEnhance.Brightness(graded).enhance(0.85)

    vignette = Image.new("L", (TARGET_WIDTH, TARGET_HEIGHT), 255)
    draw = ImageDraw.Draw(vignette)
    steps = 18
    for i in range(steps):
        alpha = int(115 + (140 * i / steps))
        pad_x = int(i * TARGET_WIDTH * 0.025)
        pad_y = int(i * TARGET_HEIGHT * 0.022)
        draw.ellipse(
            (pad_x - 260, pad_y - 260, TARGET_WIDTH - pad_x + 260, TARGET_HEIGHT - pad_y + 260),
            fill=alpha,
        )
    vignette = vignette.filter(ImageFilter.GaussianBlur(radius=65))
    dark_bg = Image.new("RGB", (TARGET_WIDTH, TARGET_HEIGHT), (8, 10, 14))
    return Image.composite(graded, dark_bg, vignette)


def _download_pollinations_image(prompt: str, seed: int, max_retries: int = 3) -> Image.Image | None:
    """Fetch a 1080x2120 Flux image from Pollinations.ai and crop bottom 200px to 1080x1920 with zero zoom."""
    encoded_prompt = quote(prompt.strip(), safe="")
    url = (
        f"https://image.pollinations.ai/prompt/{encoded_prompt}"
        f"?width={TARGET_WIDTH}&height={POLLINATIONS_HEIGHT}&model=flux&nologo=true&enhance=true&seed={seed}"
    )
    backoffs = (3, 7, 15)

    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=90)
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}")
            content_type = resp.headers.get("Content-Type", "").lower()
            if "image" not in content_type and len(resp.content) < 10_000:
                raise RuntimeError(f"Réponse non-image ({content_type})")
            img = Image.open(io.BytesIO(resp.content))
            img.load()
            return _strip_bottom_watermark(img)
        except Exception as exc:
            logger.warning("Pollinations échec (tentative %d/%d) : %s", attempt, max_retries, exc)
            if attempt < max_retries:
                time.sleep(backoffs[min(attempt - 1, len(backoffs) - 1)])
    return None


def _search_wikimedia_urls(query: str, limit: int = 6) -> list[str]:
    """Query Wikimedia Commons API for archival raster images matching a topic."""
    try:
        resp = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": query,
                "gsrnamespace": 6,
                "gsrlimit": limit,
                "prop": "imageinfo",
                "iiprop": "url|mime|size",
                "iiurlwidth": 1200,
                "format": "json",
            },
            headers=HTTP_HEADERS,
            timeout=25,
        )
        resp.raise_for_status()
        pages = resp.json().get("query", {}).get("pages", {})
    except Exception as exc:
        logger.warning("Erreur API Wikimedia Commons pour '%s': %s", query, exc)
        return []

    urls: list[str] = []
    for page in pages.values():
        infos = page.get("imageinfo", [])
        if not infos:
            continue
        info = infos[0]
        mime = str(info.get("mime", "")).lower()
        width = int(info.get("width", 0) or 0)
        if mime not in ALLOWED_WIKIMEDIA_MIMES or width < 400:
            continue
        img_url = str(info.get("thumburl") or info.get("url") or "").strip()
        if img_url:
            urls.append(img_url)
    return urls


def _download_image_from_url(url: str) -> Image.Image | None:
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=30)
        resp.raise_for_status()
        img = Image.open(io.BytesIO(resp.content))
        img.load()
        return _apply_cinematic_grade(_fit_to_vertical(img))
    except Exception as exc:
        logger.debug("Téléchargement image fallback échoué (%s) : %s", url, exc)
        return None


def _build_atmospheric_fallback(seed: int) -> Image.Image:
    """Create a moody dark gradient background if all remote providers fail."""
    rng = random.Random(seed)
    base = Image.new("RGB", (TARGET_WIDTH, TARGET_HEIGHT))
    draw = ImageDraw.Draw(base)
    top = (rng.randint(10, 22), rng.randint(12, 24), rng.randint(20, 38))
    bottom = (rng.randint(4, 12), rng.randint(5, 12), rng.randint(8, 18))
    for y in range(TARGET_HEIGHT):
        t = y / float(TARGET_HEIGHT - 1)
        color = (
            int(top[0] * (1 - t) + bottom[0] * t),
            int(top[1] * (1 - t) + bottom[1] * t),
            int(top[2] * (1 - t) + bottom[2] * t),
        )
        draw.line([(0, y), (TARGET_WIDTH, y)], fill=color)

    # Subtle glowing atmospheric orb
    glow = Image.new("RGBA", (TARGET_WIDTH, TARGET_HEIGHT), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    cx = rng.randint(280, 800)
    cy = rng.randint(500, 1250)
    gdraw.ellipse((cx - 420, cy - 420, cx + 420, cy + 420), fill=(215, 170, 75, 45))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=140))
    return Image.alpha_composite(base.convert("RGBA"), glow).convert("RGB")


def generate_scene_images(
    scenes: Sequence[Scene],
    topic: Topic,
    output_dir: Path,
) -> list[Path]:
    """Generate 1080x1920 images for all scenes using Pollinations with Wikimedia fallback."""
    output_dir.mkdir(parents=True, exist_ok=True)
    image_paths: list[Path] = []
    used_wikimedia_urls: set[str] = set()
    base_seed = abs(hash(topic.slug)) % 100_000

    for idx, scene in enumerate(scenes):
        target_path = output_dir / f"scene_{scene.index:02d}.png"
        seed = base_seed + idx * 37
        logger.info("Génération visuel scène %d/%d...", scene.index, len(scenes))

        image = _download_pollinations_image(scene.visual_prompt, seed=seed, max_retries=3)
        source_used = "pollinations"

        if image is None:
            logger.info("Fallback Wikimedia Commons pour scène %d (%s)...", scene.index, scene.wikimedia_query)
            wiki_urls = _search_wikimedia_urls(scene.wikimedia_query)
            if not wiki_urls:
                wiki_urls = _search_wikimedia_urls(topic.wikipedia_title)
            for candidate_url in wiki_urls:
                if candidate_url in used_wikimedia_urls:
                    continue
                img = _download_image_from_url(candidate_url)
                if img is not None:
                    image = img
                    used_wikimedia_urls.add(candidate_url)
                    source_used = "wikimedia"
                    break

        if image is None and topic.wikipedia_image_url and topic.wikipedia_image_url not in used_wikimedia_urls:
            logger.info("Fallback image principale Wikipedia pour scène %d...", scene.index)
            img = _download_image_from_url(topic.wikipedia_image_url)
            if img is not None:
                image = img
                used_wikimedia_urls.add(topic.wikipedia_image_url)
                source_used = "wikipedia_lead"

        if image is None:
            logger.warning("Tous les fournisseurs ont échoué pour scène %d ; fond atmosphérique généré.", scene.index)
            image = _build_atmospheric_fallback(seed)
            source_used = "atmospheric_fallback"

        image.save(target_path, format="PNG")
        logger.info("Scène %d sauvegardée (%s) : %s", scene.index, source_used, target_path.name)
        image_paths.append(target_path)

        # Polite pause between Pollinations requests to avoid rate limiting
        if idx < len(scenes) - 1:
            time.sleep(1.5)

    return image_paths


def _wrap_text_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    approx_chars: int,
) -> list[str]:
    lines = textwrap.wrap(text, width=approx_chars)
    if not lines:
        return [text]
    # Tighten wrap slightly if any line overflows max_width
    for width in range(approx_chars, 6, -1):
        candidate = textwrap.wrap(text, width=width)
        if all(draw.textbbox((0, 0), line, font=font)[2] <= max_width for line in candidate):
            return candidate
    return lines


def generate_cover(
    background_image_path: Path,
    cover_title: str,
    cover_subtitle: str,
    output_path: Path,
) -> Path:
    """Create a high-contrast 1080x1920 TikTok cover PNG using Pillow."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    bg = _fit_to_vertical(Image.open(background_image_path))
    bg = ImageEnhance.Contrast(bg).enhance(1.15)
    bg = ImageEnhance.Brightness(bg).enhance(0.58)

    # Dark cinematic gradient overlay for maximum text legibility
    overlay = Image.new("RGBA", (TARGET_WIDTH, TARGET_HEIGHT), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for y in range(TARGET_HEIGHT):
        t = y / float(TARGET_HEIGHT - 1)
        # Stronger darkening across top, middle text zone, and bottom edge
        if 0.25 <= t <= 0.72:
            alpha = 155
        elif t < 0.25:
            alpha = int(115 + (40 * (t / 0.25)))
        else:
            alpha = int(155 + (65 * ((t - 0.72) / 0.28)))
        odraw.line([(0, y), (TARGET_WIDTH, y)], fill=(6, 8, 14, alpha))

    canvas = Image.alpha_composite(bg.convert("RGBA"), overlay)
    draw = ImageDraw.Draw(canvas)

    gold = (255, 215, 0, 255)
    white = (255, 255, 255, 255)
    black = (0, 0, 0, 255)

    # Top pill badge inside 9:16 safe zone
    badge_font = _load_bold_font(38)
    badge_text = "HISTOIRE CACHÉE"
    b_box = draw.textbbox((0, 0), badge_text, font=badge_font)
    b_w = b_box[2] - b_box[0]
    b_h = b_box[3] - b_box[1]
    pill_pad_x, pill_pad_y = 38, 18
    pill_x0 = (TARGET_WIDTH - b_w) // 2 - pill_pad_x
    pill_y0 = 490
    pill_x1 = (TARGET_WIDTH + b_w) // 2 + pill_pad_x
    pill_y1 = pill_y0 + b_h + pill_pad_y * 2
    draw.rounded_rectangle((pill_x0, pill_y0, pill_x1, pill_y1), radius=26, fill=gold)
    draw.text(
        ((TARGET_WIDTH - b_w) // 2, pill_y0 + pill_pad_y - b_box[1]),
        badge_text,
        font=badge_font,
        fill=(12, 12, 16, 255),
    )

    # Main cover title
    title_text = cover_title.strip().upper()
    title_font = _load_bold_font(94)
    max_text_width = TARGET_WIDTH - 140
    title_lines = _wrap_text_lines(draw, title_text, title_font, max_text_width, approx_chars=15)
    if len(title_lines) > 4:
        title_font = _load_bold_font(76)
        title_lines = _wrap_text_lines(draw, title_text, title_font, max_text_width, approx_chars=18)

    line_heights = []
    for line in title_lines:
        bbox = draw.textbbox((0, 0), line, font=title_font, stroke_width=8)
        line_heights.append(bbox[3] - bbox[1])
    line_spacing = 24
    total_title_h = sum(line_heights) + line_spacing * max(0, len(title_lines) - 1)
    y_cursor = pill_y1 + 78

    for idx, line in enumerate(title_lines):
        bbox = draw.textbbox((0, 0), line, font=title_font, stroke_width=8)
        lw = bbox[2] - bbox[0]
        x = (TARGET_WIDTH - lw) // 2
        fill_color = gold if idx == len(title_lines) - 1 else white
        draw.text(
            (x, y_cursor - bbox[1]),
            line,
            font=title_font,
            fill=fill_color,
            stroke_width=8,
            stroke_fill=black,
        )
        y_cursor += line_heights[idx] + line_spacing

    # Gold accent bar
    bar_w = 240
    bar_y = min(y_cursor + 28, 1220)
    draw.rounded_rectangle(
        ((TARGET_WIDTH - bar_w) // 2, bar_y, (TARGET_WIDTH + bar_w) // 2, bar_y + 10),
        radius=5,
        fill=gold,
    )

    # Subtitle
    sub_text = cover_subtitle.strip().upper()
    if sub_text:
        sub_font = _load_bold_font(44)
        sub_lines = _wrap_text_lines(draw, sub_text, sub_font, max_text_width, approx_chars=26)[:2]
        sy = bar_y + 42
        for line in sub_lines:
            bbox = draw.textbbox((0, 0), line, font=sub_font, stroke_width=4)
            lw = bbox[2] - bbox[0]
            draw.text(
                ((TARGET_WIDTH - lw) // 2, sy - bbox[1]),
                line,
                font=sub_font,
                fill=(242, 244, 248, 255),
                stroke_width=4,
                stroke_fill=black,
            )
            sy += (bbox[3] - bbox[1]) + 14

    # Subtle outer frame border
    draw.rectangle((28, 28, TARGET_WIDTH - 28, TARGET_HEIGHT - 28), outline=(255, 215, 0, 110), width=3)

    canvas.convert("RGB").save(output_path, format="PNG")
    logger.info("Couverture TikTok générée : %s (%dx%d)", output_path.name, TARGET_WIDTH, TARGET_HEIGHT)
    return output_path
