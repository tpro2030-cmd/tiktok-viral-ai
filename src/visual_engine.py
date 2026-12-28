"""Hybrid visual generation (Coverr/Pixabay/Pexels HD clips, Pollinations AI 1080x2120, Wikimedia fallback) and Velox cover."""

from __future__ import annotations

import io
import json
import logging
import random
import re
import textwrap
import time
from pathlib import Path
from typing import Sequence
from urllib.parse import quote

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from src.config import (
    CHANNEL_NAME,
    COVERR_API_KEY,
    FONTS_DIR,
    HTTP_HEADERS,
    PEXELS_API_KEY,
    PIXABAY_API_KEY,
    POLLINATIONS_API_KEY,
    POLLINATIONS_FREE_INTERVAL_SEC,
    POLLINATIONS_HEIGHT,
    TARGET_HEIGHT,
    TARGET_WIDTH,
    USED_VISUALS_FILE,
)
from src.http_retry import request_with_retry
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
ALLOWED_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")

_last_pollinations_request_ts: float = 0.0


def _load_bold_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for font_path in BOLD_FONT_CANDIDATES:
        if Path(font_path).exists():
            try:
                return ImageFont.truetype(font_path, size=size)
            except OSError:
                continue
    logger.warning("Police TrueType bold introuvable ; utilisation de la police par défaut.")
    return ImageFont.load_default()


def _fit_to_canvas(img: Image.Image, width: int = TARGET_WIDTH, height: int = POLLINATIONS_HEIGHT) -> Image.Image:
    """Convert any image to RGB and center-crop/resize to target dimensions."""
    return ImageOps.fit(img.convert("RGB"), (width, height), method=Image.Resampling.LANCZOS)


def _crop_top_1920(img: Image.Image) -> Image.Image:
    """Extract clean top 1080x1920 region (cutting off any bottom AI watermark zone)."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w == TARGET_WIDTH and h >= TARGET_HEIGHT:
        return rgb.crop((0, 0, TARGET_WIDTH, TARGET_HEIGHT))
    return _fit_to_canvas(rgb, TARGET_WIDTH, TARGET_HEIGHT)


def _apply_cinematic_grade(img: Image.Image, width: int = TARGET_WIDTH, height: int = POLLINATIONS_HEIGHT) -> Image.Image:
    """Apply subtle dark cinematic contrast & vignette to archival fallback images."""
    graded = ImageEnhance.Contrast(img).enhance(1.16)
    graded = ImageEnhance.Color(graded).enhance(0.86)
    graded = ImageEnhance.Brightness(graded).enhance(0.86)

    vignette = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(vignette)
    steps = 16
    for i in range(steps):
        alpha = int(120 + (135 * i / steps))
        pad_x = int(i * width * 0.025)
        pad_y = int(i * height * 0.022)
        draw.ellipse(
            (pad_x - 240, pad_y - 240, width - pad_x + 240, height - pad_y + 240),
            fill=alpha,
        )
    vignette = vignette.filter(ImageFilter.GaussianBlur(radius=60))
    dark_bg = Image.new("RGB", (width, height), (8, 10, 14))
    return Image.composite(graded, dark_bg, vignette)


def _parse_pollinations_retry_after(resp) -> float:
    """Extract retry delay from Pollinations HTTP 402 FREE_LIMIT JSON response."""
    body = ""
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error") or {}
            if isinstance(err, dict):
                body = str(err.get("message", ""))
    except Exception:
        body = getattr(resp, "text", "") or ""
    match = re.search(r"retry after\s+(\d+(?:\.\d+)?)\s*s", body, flags=re.IGNORECASE)
    if match:
        return max(5.0, min(75.0, float(match.group(1))))
    return POLLINATIONS_FREE_INTERVAL_SEC


def _download_pollinations_image(prompt: str, seed: int) -> Image.Image | None:
    """Fetch a 1080x2120 Flux image from Pollinations AI respecting free-tier 45s pacing."""
    global _last_pollinations_request_ts
    encoded_prompt = quote(prompt.strip(), safe="")
    url = (
        f"https://image.pollinations.ai/prompt/{encoded_prompt}"
        f"?width={TARGET_WIDTH}&height={POLLINATIONS_HEIGHT}&model=flux&nologo=true&enhance=true&seed={seed}"
    )
    headers = dict(HTTP_HEADERS)
    if POLLINATIONS_API_KEY:
        headers["Authorization"] = f"Bearer {POLLINATIONS_API_KEY}"

    for attempt in range(1, 4):
        if not POLLINATIONS_API_KEY and _last_pollinations_request_ts > 0.0:
            elapsed = time.monotonic() - _last_pollinations_request_ts
            wait_sec = POLLINATIONS_FREE_INTERVAL_SEC - elapsed
            if wait_sec > 0.5:
                logger.info("Quota gratuit Pollinations (1 image / 45s) : pause de %.1fs...", wait_sec)
                time.sleep(wait_sec)

        try:
            resp = request_with_retry(
                "GET",
                url,
                headers=headers,
                timeout=90,
                max_attempts=2,
                base_delay=3.0,
                max_delay=20.0,
                label=f"Pollinations seed={seed}",
            )
            _last_pollinations_request_ts = time.monotonic()

            if resp.status_code == 402:
                raw_text = (getattr(resp, "text", "") or "").lower()
                if "free_limit" in raw_text or "retry after" in raw_text:
                    if attempt < 3:
                        wait_after = _parse_pollinations_retry_after(resp) + 2.0
                        logger.warning(
                            "Pollinations FREE_LIMIT (HTTP 402, tentative %d/3) : attente %.1fs avant nouvel essai...",
                            attempt,
                            wait_after,
                        )
                        time.sleep(wait_after)
                        continue
                logger.warning("Pollinations HTTP 402 définitif pour seed=%d : %s", seed, (getattr(resp, "text", "") or "")[:200])
                return None

            if resp.status_code != 200:
                logger.warning("Pollinations HTTP %d pour seed=%d", resp.status_code, seed)
                return None

            content_type = resp.headers.get("Content-Type", "").lower()
            if "image" not in content_type and len(resp.content) < 10_000:
                logger.warning("Pollinations réponse non-image (%s)", content_type)
                return None
            img = Image.open(io.BytesIO(resp.content))
            img.load()
            return _fit_to_canvas(img, TARGET_WIDTH, POLLINATIONS_HEIGHT)
        except Exception as exc:
            logger.warning("Pollinations échec (tentative %d/3, seed=%d) : %s", attempt, seed, exc)
            if attempt < 3:
                time.sleep(3.0 * attempt)
    return None


def _search_wikipedia_pageimages(query: str, limit: int = 5) -> list[str]:
    """Query EN/FR Wikipedia pageimages API for reliable high-res raster images."""
    urls: list[str] = []
    seen: set[str] = set()
    for lang in ("en", "fr"):
        try:
            resp = request_with_retry(
                "GET",
                f"https://{lang}.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": query,
                    "gsrlimit": limit,
                    "prop": "pageimages",
                    "piprop": "original",
                    "format": "json",
                },
                headers=HTTP_HEADERS,
                timeout=20,
                max_attempts=2,
                label=f"Wikipedia PageImages ({lang})",
            )
            if resp.status_code != 200:
                continue
            pages = resp.json().get("query", {}).get("pages", {})
        except Exception as exc:
            logger.debug("Erreur Wikipedia pageimages (%s) pour '%s': %s", lang, query, exc)
            continue

        for page in pages.values():
            orig = page.get("original") or {}
            img_url = str(orig.get("source", "")).strip()
            width = int(orig.get("width", 0) or 0)
            if not img_url or width < 400 or img_url in seen:
                continue
            path_part = img_url.split("?")[0].lower()
            if not path_part.endswith(ALLOWED_IMAGE_EXTENSIONS):
                continue
            seen.add(img_url)
            urls.append(img_url)
    return urls


def _search_wikimedia_urls(query: str, limit: int = 6) -> list[str]:
    """Query Wikimedia Commons API for raster fallback images."""
    try:
        resp = request_with_retry(
            "GET",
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
            max_attempts=3,
            label="Wikimedia Search",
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
        resp = request_with_retry(
            "GET",
            url,
            headers=HTTP_HEADERS,
            timeout=30,
            max_attempts=2,
            label="Fallback Image",
        )
        resp.raise_for_status()
        img = Image.open(io.BytesIO(resp.content))
        img.load()
        fitted = _fit_to_canvas(img, TARGET_WIDTH, POLLINATIONS_HEIGHT)
        return _apply_cinematic_grade(fitted, TARGET_WIDTH, POLLINATIONS_HEIGHT)
    except Exception as exc:
        logger.debug("Téléchargement image fallback échoué (%s) : %s", url, exc)
        return None


def _build_atmospheric_fallback(seed: int) -> Image.Image:
    """Create a moody dark 1080x2120 gradient image if every remote provider fails."""
    rng = random.Random(seed)
    base = Image.new("RGB", (TARGET_WIDTH, POLLINATIONS_HEIGHT))
    draw = ImageDraw.Draw(base)
    top = (rng.randint(10, 22), rng.randint(12, 24), rng.randint(20, 38))
    bottom = (rng.randint(4, 12), rng.randint(5, 12), rng.randint(8, 18))
    for y in range(POLLINATIONS_HEIGHT):
        t = y / float(POLLINATIONS_HEIGHT - 1)
        color = (
            int(top[0] * (1 - t) + bottom[0] * t),
            int(top[1] * (1 - t) + bottom[1] * t),
            int(top[2] * (1 - t) + bottom[2] * t),
        )
        draw.line([(0, y), (TARGET_WIDTH, y)], fill=color)

    glow = Image.new("RGBA", (TARGET_WIDTH, POLLINATIONS_HEIGHT), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    cx = rng.randint(280, 800)
    cy = rng.randint(500, 1300)
    gdraw.ellipse((cx - 420, cy - 420, cx + 420, cy + 420), fill=(255, 215, 0, 42))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=140))
    return Image.alpha_composite(base.convert("RGBA"), glow).convert("RGB")


def _search_pexels_videos(query: str, limit: int = 8) -> list[dict]:
    """Search Pexels API for vertical HD MP4 clips suitable for 9:16 TikTok B-roll."""
    if not PEXELS_API_KEY or not query.strip():
        return []
    try:
        resp = request_with_retry(
            "GET",
            "https://api.pexels.com/videos/search",
            params={
                "query": query.strip(),
                "orientation": "portrait",
                "size": "medium",
                "per_page": limit,
            },
            headers={**HTTP_HEADERS, "Authorization": PEXELS_API_KEY},
            timeout=25,
            max_attempts=3,
            label="Pexels Video Search",
        )
        if resp.status_code != 200:
            logger.warning("Pexels API HTTP %d pour '%s'", resp.status_code, query)
            return []
        videos = resp.json().get("videos", [])
    except Exception as exc:
        logger.warning("Erreur Pexels Video Search ('%s') : %s", query, exc)
        return []

    results: list[dict] = []
    for video in videos:
        vid_id = str(video.get("id", "")).strip()
        duration = float(video.get("duration", 0) or 0)
        if not vid_id or duration < 3.0:
            continue
        files = video.get("video_files", []) or []
        portrait_mp4 = [
            f for f in files
            if str(f.get("file_type", "")).lower() == "video/mp4"
            and int(f.get("height", 0) or 0) >= int(f.get("width", 0) or 0)
            and 700 <= int(f.get("width", 0) or 0) <= 1440
            and f.get("link")
        ]
        if not portrait_mp4:
            # Accept any MP4 >= 720px tall as secondary choice
            portrait_mp4 = [
                f for f in files
                if str(f.get("file_type", "")).lower() == "video/mp4"
                and int(f.get("height", 0) or 0) >= 720
                and f.get("link")
            ]
        if not portrait_mp4:
            continue
        best = sorted(portrait_mp4, key=lambda f: abs(int(f.get("width", 1080) or 1080) - TARGET_WIDTH))[0]
        results.append(
            {
                "id": f"pexels:{vid_id}",
                "provider": "pexels_video",
                "url": str(best["link"]).strip(),
                "width": int(best.get("width", 0) or 0),
                "height": int(best.get("height", 0) or 0),
                "duration": duration,
            }
        )
    return results


def _clean_pixabay_query(query: str) -> str:
    """Sanitize and truncate search query to stay well under Pixabay's 100-char limit."""
    cleaned = re.sub(r"[^0-9A-Za-zÀ-ÿ\s-]+", " ", query or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -")
    if len(cleaned) > 80:
        cleaned = cleaned[:80].rsplit(" ", 1)[0].strip()
    return cleaned


def _search_pixabay_videos(query: str, limit: int = 10) -> list[dict]:
    """Search Pixabay API for free HD MP4 stock clips (prioritizing portrait orientation)."""
    cleaned_query = _clean_pixabay_query(query)
    if not PIXABAY_API_KEY or not cleaned_query:
        return []

    per_page = max(3, min(20, limit))

    def _run_query(q: str) -> list[dict]:
        try:
            resp = request_with_retry(
                "GET",
                "https://pixabay.com/api/videos/",
                params={
                    "key": PIXABAY_API_KEY,
                    "q": q,
                    "safesearch": "true",
                    "per_page": per_page,
                },
                headers=HTTP_HEADERS,
                timeout=25,
                max_attempts=3,
                label="Pixabay Video Search",
            )
            if resp.status_code != 200:
                logger.warning("Pixabay API HTTP %d pour '%s'", resp.status_code, q)
                return []
            return list(resp.json().get("hits", []) or [])
        except Exception as exc:
            # Avoid logging exc strings that could include the query URL containing the API key
            logger.warning("Erreur Pixabay Video Search ('%s') : %s", q, type(exc).__name__)
            return []

    hits = _run_query(cleaned_query)
    words = cleaned_query.split()
    if not hits and len(words) > 2:
        shorter = " ".join(words[:2])
        logger.debug("Aucun résultat Pixabay pour '%s', nouvel essai avec '%s'...", cleaned_query, shorter)
        hits = _run_query(shorter)

    results: list[dict] = []
    for hit in hits:
        vid_id = str(hit.get("id", "")).strip()
        duration = float(hit.get("duration", 0) or 0)
        if not vid_id or duration < 3.0:
            continue
        videos = hit.get("videos") or {}
        chosen = None
        for variant in ("large", "medium", "small"):
            info = videos.get(variant) or {}
            url = str(info.get("url", "")).strip()
            height = int(info.get("height", 0) or 0)
            size = int(info.get("size", 0) or 0)
            if url and height >= 720 and (size == 0 or size <= 40_000_000):
                chosen = info
                break
        if chosen is None:
            for variant in ("medium", "large", "small"):
                info = videos.get(variant) or {}
                url = str(info.get("url", "")).strip()
                height = int(info.get("height", 0) or 0)
                if url and height >= 540:
                    chosen = info
                    break
        if chosen is None:
            continue
        results.append(
            {
                "id": f"pixabay:{vid_id}",
                "provider": "pixabay_video",
                "url": str(chosen["url"]).strip(),
                "width": int(chosen.get("width", 0) or 0),
                "height": int(chosen.get("height", 0) or 0),
                "duration": duration,
            }
        )

    # Prioritize portrait clips (height >= width), then resolution closest to 1080
    results.sort(
        key=lambda c: (
            0 if c["height"] >= c["width"] else 1,
            abs(c["height"] - TARGET_HEIGHT) if c["height"] >= c["width"] else abs(c["height"] - 1080),
            -c["height"],
        )
    )
    return results


def load_used_visuals(path: Path = USED_VISUALS_FILE) -> dict[str, list[str]]:
    """Load persisted stock clip IDs and Wikimedia URLs already used in previous videos."""
    if not path.exists():
        return {"stock_ids": [], "wikimedia_urls": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            stock_ids = [str(x) for x in (raw.get("stock_ids") or []) if str(x).strip()]
            wiki_urls = [str(x) for x in (raw.get("wikimedia_urls") or []) if str(x).strip()]
            return {"stock_ids": stock_ids, "wikimedia_urls": wiki_urls}
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Impossible de lire %s (%s) — mémoire visuelle vierge.", path, exc)
    return {"stock_ids": [], "wikimedia_urls": []}


def save_used_visuals(
    state: dict[str, list[str]],
    path: Path = USED_VISUALS_FILE,
    max_entries: int = 160,
) -> None:
    """Persist deduplicated rolling history of used stock clip IDs & Wikimedia URLs."""
    def _dedup_tail(items: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in reversed(items):
            key = str(item).strip()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(key)
            if len(out) >= max_entries:
                break
        out.reverse()
        return out

    cleaned = {
        "stock_ids": _dedup_tail(state.get("stock_ids") or []),
        "wikimedia_urls": _dedup_tail(state.get("wikimedia_urls") or []),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _search_coverr_videos(
    query: str,
    limit: int = 20,
    disabled_providers: set[str] | None = None,
    error_counts: dict[str, int] | None = None,
    page: int = 1,
    sort: str = "popular",
) -> list[dict]:
    """Search Coverr API for free, watermark-free HD MP4 stock clips (prioritizing vertical)."""
    if disabled_providers is not None and "Coverr" in disabled_providers:
        return []
    cleaned_query = _clean_pixabay_query(query)
    if not COVERR_API_KEY or not cleaned_query:
        return []

    page_size = max(3, min(20, limit))
    safe_page = max(1, int(page))
    safe_sort = (sort or "popular").strip() or "popular"

    def _run_query(q: str) -> list[dict]:
        try:
            resp = request_with_retry(
                "GET",
                "https://api.coverr.co/videos",
                params={
                    "query": q,
                    "urls": "true",
                    "filter": "is_premium:false",
                    "sort": safe_sort,
                    "page": safe_page,
                    "page_size": page_size,
                },
                headers={**HTTP_HEADERS, "x-api-key": COVERR_API_KEY},
                timeout=25,
                max_attempts=3,
                label="Coverr Video Search",
            )
            if resp.status_code in (401, 402, 403, 429):
                logger.warning(
                    "Coverr indisponible ou quota atteint (HTTP %d) — bascule automatique sur le rendu boosté Pollinations + caméra dynamique + musique suspense pour le reste de la vidéo.",
                    resp.status_code,
                )
                if disabled_providers is not None:
                    disabled_providers.add("Coverr")
                return []
            if resp.status_code != 200:
                logger.warning("Coverr API HTTP %d pour '%s'", resp.status_code, q)
                return []
            if error_counts is not None:
                error_counts["Coverr"] = 0
            return list(resp.json().get("hits", []) or [])
        except Exception as exc:
            # Never log exception strings that might reference request headers/tokens
            logger.warning("Erreur Coverr Video Search ('%s') : %s", q, type(exc).__name__)
            if error_counts is not None:
                count = error_counts.get("Coverr", 0) + 1
                error_counts["Coverr"] = count
                if count >= 2 and disabled_providers is not None:
                    disabled_providers.add("Coverr")
                    logger.warning(
                        "Coverr indisponible (%d erreurs consécutives) — bascule automatique sur le rendu boosté Pollinations + caméra dynamique + musique suspense pour le reste de la vidéo.",
                        count,
                    )
            return []

    hits = _run_query(cleaned_query)
    words = cleaned_query.split()
    if (
        not hits
        and len(words) > 2
        and not (disabled_providers is not None and "Coverr" in disabled_providers)
    ):
        shorter = " ".join(words[:2])
        logger.debug("Aucun résultat Coverr pour '%s', nouvel essai avec '%s'...", cleaned_query, shorter)
        hits = _run_query(shorter)

    results: list[dict] = []
    for hit in hits:
        if hit.get("is_premium") is True:
            continue
        vid_id = str(hit.get("id", "")).strip()
        duration = float(hit.get("duration", 0) or 0)
        if not vid_id or duration < 3.0:
            continue
        urls = hit.get("urls") or {}
        url = str(urls.get("mp4_download") or urls.get("mp4") or "").strip()
        if not url:
            continue
        w = int(hit.get("max_width", 0) or 0)
        h = int(hit.get("max_height", 0) or 0)
        is_vertical = bool(hit.get("is_vertical", False)) or (h > 0 and h >= w)
        results.append(
            {
                "id": f"coverr:{vid_id}",
                "provider": "coverr_video",
                "url": url,
                "width": w,
                "height": h,
                "duration": duration,
                "is_vertical": is_vertical,
            }
        )

    # Shuffle within vertical/landscape buckets so repeated broad queries don't always pick index 0
    rng = random.Random(f"{cleaned_query}:{safe_page}:{safe_sort}:{int(time.time() // 300)}")
    vertical = [c for c in results if c["is_vertical"]]
    landscape = [c for c in results if not c["is_vertical"]]
    rng.shuffle(vertical)
    rng.shuffle(landscape)
    return vertical + landscape


def _download_stock_video(video_url: str, output_path: Path, label: str = "Stock Video Download") -> Path | None:
    """Download a stock MP4 clip to output_path and validate minimum size."""
    try:
        resp = request_with_retry(
            "GET",
            video_url,
            headers=HTTP_HEADERS,
            timeout=60,
            max_attempts=2,
            label=label,
        )
        if resp.status_code != 200 or len(resp.content) < 50_000:
            return None
        output_path.write_bytes(resp.content)
        return output_path
    except Exception as exc:
        logger.debug("Téléchargement vidéo stock échoué (%s) : %s", label, type(exc).__name__)
        return None


def _download_pexels_video(video_url: str, output_path: Path) -> Path | None:
    """Backward-compatible wrapper for downloading a Pexels MP4 clip."""
    return _download_stock_video(video_url, output_path, label="Pexels Video Download")


def _try_fetch_stock_video(
    stock_query: str,
    fallback_query: str,
    mp4_path: Path,
    used_stock_ids: set[str],
    disabled_providers: set[str] | None = None,
    error_counts: dict[str, int] | None = None,
) -> tuple[Path, dict] | None:
    """Try Coverr (with auto-pagination past already-used clips), Pixabay, then Pexels."""
    providers: list[tuple[str, object]] = []
    if COVERR_API_KEY:
        providers.append(("Coverr", _search_coverr_videos))
    if PIXABAY_API_KEY:
        providers.append(("Pixabay", _search_pixabay_videos))
    if PEXELS_API_KEY:
        providers.append(("Pexels", _search_pexels_videos))

    for provider_name, search_fn in providers:
        if disabled_providers is not None and provider_name in disabled_providers:
            continue
        if provider_name == "Coverr":
            for page, sort in ((1, "popular"), (2, "popular"), (1, "newest")):
                if disabled_providers is not None and "Coverr" in disabled_providers:
                    break
                candidates = search_fn(
                    stock_query,
                    disabled_providers=disabled_providers,
                    error_counts=error_counts,
                    page=page,
                    sort=sort,
                )
                if (
                    not candidates
                    and fallback_query
                    and fallback_query != stock_query
                    and not (disabled_providers is not None and "Coverr" in disabled_providers)
                ):
                    candidates = search_fn(
                        fallback_query,
                        disabled_providers=disabled_providers,
                        error_counts=error_counts,
                        page=page,
                        sort=sort,
                    )
                for cand in candidates:
                    if cand["id"] in used_stock_ids:
                        continue
                    downloaded = _download_stock_video(
                        cand["url"],
                        mp4_path,
                        label=f"{provider_name} Video Download",
                    )
                    if downloaded is not None:
                        used_stock_ids.add(cand["id"])
                        return downloaded, cand
                if not candidates:
                    break
            continue

        candidates = search_fn(stock_query)
        if not candidates and fallback_query and fallback_query != stock_query:
            candidates = search_fn(fallback_query)
        for cand in candidates:
            if cand["id"] in used_stock_ids:
                continue
            downloaded = _download_stock_video(
                cand["url"],
                mp4_path,
                label=f"{provider_name} Video Download",
            )
            if downloaded is not None:
                used_stock_ids.add(cand["id"])
                return downloaded, cand
    return None


def generate_scene_images(
    scenes: Sequence[Scene],
    topic: Topic,
    output_dir: Path,
    prefer_stock_video: bool = True,
    used_visuals_path: Path = USED_VISUALS_FILE,
) -> list[Path]:
    """Generate hybrid scene assets with persistent cross-video deduplication across runs."""
    output_dir.mkdir(parents=True, exist_ok=True)
    asset_paths: list[Path] = []
    used_state = load_used_visuals(used_visuals_path)
    used_wikimedia_urls: set[str] = set(used_state["wikimedia_urls"])
    used_stock_ids: set[str] = set(used_state["stock_ids"])
    new_stock_ids: list[str] = []
    new_wiki_urls: list[str] = []
    disabled_providers: set[str] = set()
    error_counts: dict[str, int] = {}
    base_seed = abs(hash(f"{topic.slug}:{int(time.time())}")) % 100_000
    has_stock_api = bool(COVERR_API_KEY or PIXABAY_API_KEY or PEXELS_API_KEY)
    use_stock = bool(prefer_stock_video and has_stock_api)

    if used_stock_ids or used_wikimedia_urls:
        logger.info(
            "Mémoire anti-doublon visuel : %d clips stock & %d images déjà utilisés exclus.",
            len(used_stock_ids),
            len(used_wikimedia_urls),
        )

    for idx, scene in enumerate(scenes):
        png_path = output_dir / f"scene_{scene.index:02d}.png"
        mp4_path = output_dir / f"scene_{scene.index:02d}.mp4"
        seed = base_seed + idx * 37
        stock_query = (getattr(scene, "stock_video_query", "") or scene.wikimedia_query).strip()
        logger.info("Génération visuel scène %d/%d...", scene.index, len(scenes))

        # For live-action formats (scenes 2..N), prefer real HD stock video clips when key is configured
        if idx >= 1 and use_stock:
            fetched = _try_fetch_stock_video(
                stock_query,
                scene.wikimedia_query,
                mp4_path,
                used_stock_ids,
                disabled_providers=disabled_providers,
                error_counts=error_counts,
            )
            if fetched is not None:
                downloaded, cand = fetched
                new_stock_ids.append(str(cand["id"]))
                logger.info(
                    "Scène %d sauvegardée (%s, %dx%d, %.1fs) : %s",
                    scene.index,
                    cand.get("provider", "stock_video"),
                    cand["width"],
                    cand["height"],
                    cand["duration"],
                    downloaded.name,
                )
                asset_paths.append(downloaded)
                continue

        image = _download_pollinations_image(scene.visual_prompt, seed=seed)
        source_used = "pollinations"

        if image is None and idx == 0 and use_stock:
            fetched = _try_fetch_stock_video(
                stock_query,
                scene.wikimedia_query,
                mp4_path,
                used_stock_ids,
                disabled_providers=disabled_providers,
                error_counts=error_counts,
            )
            if fetched is not None:
                downloaded, cand = fetched
                new_stock_ids.append(str(cand["id"]))
                logger.info(
                    "Scène %d sauvegardée (%s_hook, %dx%d, %.1fs) : %s",
                    scene.index,
                    cand.get("provider", "stock_video"),
                    cand["width"],
                    cand["height"],
                    cand["duration"],
                    downloaded.name,
                )
                asset_paths.append(downloaded)
                continue

        if image is None:
            logger.info("Fallback Wikipedia pageimages (EN/FR) pour scène %d (%s)...", scene.index, scene.wikimedia_query)
            page_urls = _search_wikipedia_pageimages(scene.wikimedia_query)
            if not page_urls:
                page_urls = _search_wikipedia_pageimages(topic.title)
            for candidate_url in page_urls:
                if candidate_url in used_wikimedia_urls:
                    continue
                img = _download_image_from_url(candidate_url)
                if img is not None:
                    image = img
                    used_wikimedia_urls.add(candidate_url)
                    new_wiki_urls.append(candidate_url)
                    source_used = "wikipedia_pageimages"
                    break

        if image is None:
            logger.info("Fallback Wikimedia Commons pour scène %d (%s)...", scene.index, scene.wikimedia_query)
            wiki_urls = _search_wikimedia_urls(scene.wikimedia_query)
            if not wiki_urls:
                wiki_urls = _search_wikimedia_urls(topic.title)
            for candidate_url in wiki_urls:
                if candidate_url in used_wikimedia_urls:
                    continue
                img = _download_image_from_url(candidate_url)
                if img is not None:
                    image = img
                    used_wikimedia_urls.add(candidate_url)
                    new_wiki_urls.append(candidate_url)
                    source_used = "wikimedia"
                    break

        if image is None and topic.fallback_image_url and topic.fallback_image_url not in used_wikimedia_urls:
            logger.info("Fallback image principale source pour scène %d...", scene.index)
            img = _download_image_from_url(topic.fallback_image_url)
            if img is not None:
                image = img
                used_wikimedia_urls.add(topic.fallback_image_url)
                new_wiki_urls.append(topic.fallback_image_url)
                source_used = "source_lead"

        if image is None:
            logger.warning("Tous les fournisseurs ont échoué pour scène %d ; fond atmosphérique généré.", scene.index)
            image = _build_atmospheric_fallback(seed)
            source_used = "atmospheric_fallback"

        image.save(png_path, format="PNG")
        logger.info("Scène %d sauvegardée (%s, %dx%d) : %s", scene.index, source_used, image.size[0], image.size[1], png_path.name)
        asset_paths.append(png_path)

    if new_stock_ids or new_wiki_urls:
        used_state["stock_ids"] = used_state.get("stock_ids", []) + new_stock_ids
        used_state["wikimedia_urls"] = used_state.get("wikimedia_urls", []) + new_wiki_urls
        save_used_visuals(used_state, used_visuals_path)

    return asset_paths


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
    """Create a crisp 1080x1920 Velox TikTok cover PNG cropped clean of watermarks."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if background_image_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and background_image_path.exists():
        bg = _crop_top_1920(Image.open(background_image_path))
    else:
        logger.info("Couverture : asset principal vidéo (%s), utilisation d'un fond atmosphérique sombre.", background_image_path.name)
        bg = _crop_top_1920(_build_atmospheric_fallback(abs(hash(cover_title)) % 100_000))
    bg = ImageEnhance.Contrast(bg).enhance(1.16)
    bg = ImageEnhance.Brightness(bg).enhance(0.56)

    overlay = Image.new("RGBA", (TARGET_WIDTH, TARGET_HEIGHT), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for y in range(TARGET_HEIGHT):
        t = y / float(TARGET_HEIGHT - 1)
        if 0.25 <= t <= 0.72:
            alpha = 155
        elif t < 0.25:
            alpha = int(110 + (45 * (t / 0.25)))
        else:
            alpha = int(155 + (65 * ((t - 0.72) / 0.28)))
        odraw.line([(0, y), (TARGET_WIDTH, y)], fill=(6, 8, 14, alpha))

    canvas = Image.alpha_composite(bg.convert("RGBA"), overlay)
    draw = ImageDraw.Draw(canvas)

    gold = (255, 215, 0, 255)
    white = (255, 255, 255, 255)
    black = (0, 0, 0, 255)

    # VELOX pill badge
    badge_font = _load_bold_font(42)
    badge_text = CHANNEL_NAME.upper()
    b_box = draw.textbbox((0, 0), badge_text, font=badge_font)
    b_w = b_box[2] - b_box[0]
    b_h = b_box[3] - b_box[1]
    pill_pad_x, pill_pad_y = 44, 18
    pill_x0 = (TARGET_WIDTH - b_w) // 2 - pill_pad_x
    pill_y0 = 490
    pill_x1 = (TARGET_WIDTH + b_w) // 2 + pill_pad_x
    pill_y1 = pill_y0 + b_h + pill_pad_y * 2
    draw.rounded_rectangle((pill_x0, pill_y0, pill_x1, pill_y1), radius=28, fill=gold)
    draw.text(
        ((TARGET_WIDTH - b_w) // 2, pill_y0 + pill_pad_y - b_box[1]),
        badge_text,
        font=badge_font,
        fill=(10, 12, 16, 255),
    )

    # Main title
    title_text = cover_title.strip().upper()
    title_font = _load_bold_font(94)
    max_text_width = TARGET_WIDTH - 140
    title_lines = _wrap_text_lines(draw, title_text, title_font, max_text_width, approx_chars=15)
    if len(title_lines) > 4:
        title_font = _load_bold_font(76)
        title_lines = _wrap_text_lines(draw, title_text, title_font, max_text_width, approx_chars=18)

    line_heights = [draw.textbbox((0, 0), line, font=title_font, stroke_width=8)[3] - draw.textbbox((0, 0), line, font=title_font, stroke_width=8)[1] for line in title_lines]
    line_spacing = 24
    y_cursor = pill_y1 + 78

    for idx, line in enumerate(title_lines):
        bbox = draw.textbbox((0, 0), line, font=title_font, stroke_width=8)
        lw = bbox[2] - bbox[0]
        fill_color = gold if idx == len(title_lines) - 1 else white
        draw.text(
            ((TARGET_WIDTH - lw) // 2, y_cursor - bbox[1]),
            line,
            font=title_font,
            fill=fill_color,
            stroke_width=8,
            stroke_fill=black,
        )
        y_cursor += line_heights[idx] + line_spacing

    bar_w = 240
    bar_y = min(y_cursor + 28, 1220)
    draw.rounded_rectangle(
        ((TARGET_WIDTH - bar_w) // 2, bar_y, (TARGET_WIDTH + bar_w) // 2, bar_y + 10),
        radius=5,
        fill=gold,
    )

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

    draw.rectangle((28, 28, TARGET_WIDTH - 28, TARGET_HEIGHT - 28), outline=(255, 215, 0, 110), width=3)

    canvas.convert("RGB").save(output_path, format="PNG")
    logger.info("Couverture Velox générée : %s (%dx%d)", output_path.name, TARGET_WIDTH, TARGET_HEIGHT)
    return output_path


def _strip_non_latin(text: str) -> str:
    """Keep printable ASCII + French accented Latin chars so Montserrat-Black never renders missing glyphs."""
    cleaned = re.sub(r"[^\x20-\x7e\u00c0-\u024f\u2019'\-?!.,:%()/&+]", " ", text or "")
    return re.sub(r"\s+", " ", cleaned).strip()


def generate_story_card(
    background_image_path: Path,
    category: str,
    cover_title: str,
    story_question: str,
    option_a: str,
    option_b: str,
    output_path: Path,
) -> Path:
    """Create a 1080x1920 Velox interactive Story Quiz JPEG ready for TikTok Story."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if (
        background_image_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
        and background_image_path.exists()
    ):
        bg = _crop_top_1920(Image.open(background_image_path))
    else:
        bg = _crop_top_1920(_build_atmospheric_fallback(abs(hash(cover_title or story_question)) % 100_000))

    bg = ImageEnhance.Contrast(bg).enhance(1.15)
    bg = ImageEnhance.Brightness(bg).enhance(0.48)

    overlay = Image.new("RGBA", (TARGET_WIDTH, TARGET_HEIGHT), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for y in range(TARGET_HEIGHT):
        t = y / float(TARGET_HEIGHT - 1)
        if 0.16 <= t <= 0.78:
            alpha = 158
        elif t < 0.16:
            alpha = int(125 + (33 * (t / 0.16)))
        else:
            alpha = int(158 + (68 * ((t - 0.78) / 0.22)))
        odraw.line([(0, y), (TARGET_WIDTH, y)], fill=(6, 8, 14, alpha))

    canvas = Image.alpha_composite(bg.convert("RGBA"), overlay)
    draw = ImageDraw.Draw(canvas)

    gold = (255, 215, 0, 255)
    white = (255, 255, 255, 255)
    black = (0, 0, 0, 255)
    dark_card = (14, 18, 28, 224)

    # Top gold pill badge
    badge_font = _load_bold_font(38)
    badge_text = "SONDAGE VELOX"
    b_box = draw.textbbox((0, 0), badge_text, font=badge_font)
    b_w = b_box[2] - b_box[0]
    b_h = b_box[3] - b_box[1]
    pad_x, pad_y = 42, 18
    px0 = (TARGET_WIDTH - b_w) // 2 - pad_x
    py0 = 300
    px1 = (TARGET_WIDTH + b_w) // 2 + pad_x
    py1 = py0 + b_h + pad_y * 2
    draw.rounded_rectangle((px0, py0, px1, py1), radius=30, fill=gold)
    draw.text(
        ((TARGET_WIDTH - b_w) // 2, py0 + pad_y - b_box[1]),
        badge_text,
        font=badge_font,
        fill=(10, 12, 16, 255),
    )

    # Category subtitle
    cat_text = _strip_non_latin(category).upper()
    if cat_text:
        cat_font = _load_bold_font(30)
        c_box = draw.textbbox((0, 0), cat_text, font=cat_font)
        c_w = c_box[2] - c_box[0]
        draw.text(
            ((TARGET_WIDTH - c_w) // 2, py1 + 26 - c_box[1]),
            cat_text,
            font=cat_font,
            fill=(208, 214, 226, 255),
        )

    # Main question
    question_clean = (
        _strip_non_latin(story_question)
        or f"Tu connaissais ce secret : {_strip_non_latin(cover_title)} ?"
    ).upper()
    q_font = _load_bold_font(74)
    max_q_width = TARGET_WIDTH - 180
    q_lines = _wrap_text_lines(draw, question_clean, q_font, max_q_width, approx_chars=18)
    if len(q_lines) > 4:
        q_font = _load_bold_font(60)
        q_lines = _wrap_text_lines(draw, question_clean, q_font, max_q_width, approx_chars=22)[:5]

    q_line_heights = [
        draw.textbbox((0, 0), line, font=q_font, stroke_width=7)[3]
        - draw.textbbox((0, 0), line, font=q_font, stroke_width=7)[1]
        for line in q_lines
    ]
    total_q_h = sum(q_line_heights) + max(0, len(q_lines) - 1) * 20
    q_zone_top, q_zone_bottom = 470, 920
    y_cursor = q_zone_top + max(0, (q_zone_bottom - q_zone_top - total_q_h) // 2)
    for idx, line in enumerate(q_lines):
        bbox = draw.textbbox((0, 0), line, font=q_font, stroke_width=7)
        lw = bbox[2] - bbox[0]
        draw.text(
            ((TARGET_WIDTH - lw) // 2, y_cursor - bbox[1]),
            line,
            font=q_font,
            fill=white,
            stroke_width=7,
            stroke_fill=black,
        )
        y_cursor += q_line_heights[idx] + 20

    # Option cards A & B
    opt_a = (_strip_non_latin(option_a) or "OUI, JE SAVAIS").upper()[:28]
    opt_b = (_strip_non_latin(option_b) or "NON, CHOQUE").upper()[:28]
    card_x0, card_x1 = 110, TARGET_WIDTH - 110
    card_h = 130
    opt_font = _load_bold_font(44)
    letter_font = _load_bold_font(46)

    for idx, (letter, opt_text) in enumerate((("A", opt_a), ("B", opt_b))):
        cy0 = 980 + idx * 165
        cy1 = cy0 + card_h
        draw.rounded_rectangle((card_x0, cy0, card_x1, cy1), radius=28, fill=dark_card, outline=gold, width=4)

        # Gold letter badge
        lx0, ly0, lx1, ly1 = card_x0 + 26, cy0 + 25, card_x0 + 106, cy1 - 25
        draw.rounded_rectangle((lx0, ly0, lx1, ly1), radius=20, fill=gold)
        lt_box = draw.textbbox((0, 0), letter, font=letter_font)
        lt_w = lt_box[2] - lt_box[0]
        lt_h = lt_box[3] - lt_box[1]
        draw.text(
            ((lx0 + lx1 - lt_w) // 2, (ly0 + ly1 - lt_h) // 2 - lt_box[1]),
            letter,
            font=letter_font,
            fill=(10, 12, 16, 255),
        )

        # Option label
        use_font = opt_font
        max_opt_w = card_x1 - (lx1 + 56)
        ob = draw.textbbox((0, 0), opt_text, font=use_font)
        if (ob[2] - ob[0]) > max_opt_w:
            use_font = _load_bold_font(34)
            ob = draw.textbbox((0, 0), opt_text, font=use_font)
        oh = ob[3] - ob[1]
        draw.text(
            (lx1 + 30, (cy0 + cy1 - oh) // 2 - ob[1]),
            opt_text,
            font=use_font,
            fill=white,
        )

    # Bottom CTA pill (above TikTok Story reply box)
    cta_font = _load_bold_font(34)
    cta_text = "REPONSE DANS LA DERNIERE VIDEO"
    cb = draw.textbbox((0, 0), cta_text, font=cta_font)
    cw, ch = cb[2] - cb[0], cb[3] - cb[1]
    cta_x0 = (TARGET_WIDTH - cw) // 2 - 42
    cta_y0 = 1420
    cta_x1 = (TARGET_WIDTH + cw) // 2 + 42
    cta_y1 = cta_y0 + ch + 38
    draw.rounded_rectangle((cta_x0, cta_y0, cta_x1, cta_y1), radius=30, fill=gold)
    draw.text(
        ((TARGET_WIDTH - cw) // 2, cta_y0 + 19 - cb[1]),
        cta_text,
        font=cta_font,
        fill=(10, 12, 16, 255),
    )

    handle_font = _load_bold_font(30)
    handle_text = "@VELOX.FR  -  DIS TON CHOIX EN REPONSE"
    hb = draw.textbbox((0, 0), handle_text, font=handle_font)
    hw = hb[2] - hb[0]
    draw.text(
        ((TARGET_WIDTH - hw) // 2, cta_y1 + 26 - hb[1]),
        handle_text,
        font=handle_font,
        fill=(235, 238, 246, 255),
    )

    draw.rectangle((28, 28, TARGET_WIDTH - 28, TARGET_HEIGHT - 28), outline=(255, 215, 0, 110), width=3)

    canvas.convert("RGB").save(output_path, format="JPEG", quality=90, optimize=True)
    logger.info("Carte Story Velox générée : %s (%dx%d)", output_path.name, TARGET_WIDTH, TARGET_HEIGHT)
    return output_path

