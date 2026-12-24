"""Push notification helper for Velox — sends ready-to-copy TikTok captions via ntfy."""

from __future__ import annotations

import logging
import os
import re
import time
import unicodedata
from pathlib import Path

import requests

from src.config import HTTP_HEADERS, NTFY_SERVER, NTFY_TOPIC
from src.http_retry import RETRYABLE_STATUS_CODES

logger = logging.getLogger(__name__)

_TYPOGRAPHIC_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("\u2019", "'"),
    ("\u2018", "'"),
    ("\u201c", '"'),
    ("\u201d", '"'),
    ("\u2014", "-"),
    ("\u2013", "-"),
    ("\u2026", "..."),
    ("\u0153", "oe"),
    ("\u0152", "OE"),
    ("\u00e6", "ae"),
    ("\u00c6", "AE"),
)


def _sanitize_http_header(text: str, max_len: int = 90) -> str:
    """Convert text to safe single-line ASCII so HTTP headers never fail latin-1 encoding."""
    cleaned = text or ""
    for src, dst in _TYPOGRAPHIC_REPLACEMENTS:
        cleaned = cleaned.replace(src, dst)
    cleaned = unicodedata.normalize("NFKD", cleaned).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


def _resolve_ntfy_target() -> tuple[str, str]:
    topic = (os.getenv("NTFY_TOPIC", "") or NTFY_TOPIC).strip()
    server = (os.getenv("NTFY_SERVER", "") or NTFY_SERVER).strip().rstrip("/") or "https://ntfy.sh"
    return topic, server


def _send_ntfy_request(
    method: str,
    url: str,
    data: bytes,
    headers: dict[str, str],
    *,
    timeout: float = 15.0,
    label: str = "ntfy-push",
    success_msg: str = "Notification push téléphone envoyée avec succès.",
) -> bool:
    """Send an ntfy HTTP request with backoff without ever logging the secret topic URL."""
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        try:
            resp = requests.request(method, url, data=data, headers=headers, timeout=timeout)
        except Exception as exc:
            if attempt >= max_attempts:
                logger.warning("Échec %s (%s).", label, type(exc).__name__)
                return False
            delay = 1.5 * (2 ** (attempt - 1))
            logger.warning(
                "[%s] Erreur réseau (%s, tentative %d/%d) — nouvel essai dans %.1fs",
                label,
                type(exc).__name__,
                attempt,
                max_attempts,
                delay,
            )
            time.sleep(delay)
            continue

        if 200 <= resp.status_code < 300:
            logger.info(success_msg)
            return True

        if resp.status_code in RETRYABLE_STATUS_CODES and attempt < max_attempts:
            delay = 1.5 * (2 ** (attempt - 1))
            logger.warning(
                "[%s] HTTP %d (tentative %d/%d) — nouvel essai dans %.1fs",
                label,
                resp.status_code,
                attempt,
                max_attempts,
                delay,
            )
            time.sleep(delay)
            continue

        logger.warning("Échec %s (HTTP %d).", label, resp.status_code)
        return False

    return False


def format_tiktok_caption(description: str, hashtags: list[str]) -> str:
    """Build a clean ready-to-copy caption body containing only description and unique hashtags."""
    clean_desc = (description or "").strip()
    unique_tags: list[str] = []
    seen: set[str] = set()
    for raw_tag in hashtags or []:
        tag = raw_tag.strip()
        if not tag:
            continue
        if not tag.startswith("#"):
            tag = f"#{tag}"
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        unique_tags.append(tag)

    # Strip trailing hashtags from description if already included in the hashtags list
    if clean_desc and seen:
        desc_tokens = clean_desc.split()
        while desc_tokens and desc_tokens[-1].startswith("#") and desc_tokens[-1].casefold() in seen:
            desc_tokens.pop()
        clean_desc = " ".join(desc_tokens).strip() or clean_desc

    tags_line = " ".join(unique_tags)
    if clean_desc and tags_line:
        return f"{clean_desc}\n\n{tags_line}"
    return clean_desc or tags_line


def send_caption_notification(
    title: str,
    cover_title: str,
    description: str,
    hashtags: list[str],
    duration_sec: float,
    publish_note: str = "",
) -> bool:
    """Send ready-to-copy TikTok description & hashtags to the user's phone via ntfy.

    Never logs the private NTFY_TOPIC or full URL, and never raises so the pipeline cannot break.
    """
    del publish_note  # Keep notification body strictly copy-ready (description + hashtags only).

    topic, server = _resolve_ntfy_target()
    if not topic:
        logger.info("Notification téléphone ignorée (NTFY_TOPIC non configuré).")
        return False

    body = format_tiktok_caption(description, hashtags)
    if not body:
        logger.warning("Notification téléphone ignorée (description et hashtags vides).")
        return False

    header_title = _sanitize_http_header(f"Velox pret ({duration_sec:.0f}s) - {cover_title or title}")
    headers = {
        "User-Agent": HTTP_HEADERS["User-Agent"],
        "Content-Type": "text/plain; charset=utf-8",
        "Title": header_title or "Velox pret",
        "Tags": "clapper,sparkles",
        "Priority": "default",
    }
    return _send_ntfy_request(
        "POST",
        f"{server}/{topic}",
        body.encode("utf-8"),
        headers,
        timeout=15.0,
        label="ntfy-push",
        success_msg="Notification push téléphone envoyée avec succès (description + hashtags prêts à copier).",
    )


def send_story_image_notification(
    image_path: Path,
    cover_title: str,
    story_question: str,
) -> bool:
    """Upload the 1080x1920 Velox Story Quiz JPEG directly to the user's phone via ntfy."""
    topic, server = _resolve_ntfy_target()
    if not topic or not image_path.exists():
        logger.info("Envoi carte Story ignoré (NTFY_TOPIC absent ou fichier introuvable).")
        return False

    try:
        image_bytes = image_path.read_bytes()
    except OSError as exc:
        logger.warning("Impossible de lire la carte Story (%s).", type(exc).__name__)
        return False

    filename = _sanitize_http_header(image_path.name, max_len=60) or "velox_story.jpg"
    headers = {
        "User-Agent": HTTP_HEADERS["User-Agent"],
        "Filename": filename,
        "Title": _sanitize_http_header(f"Story Velox prete - {cover_title}") or "Story Velox prete",
        "Message": _sanitize_http_header(
            f"Publie en Story TikTok (+ sticker Sondage) : {story_question}",
            max_len=160,
        ),
        "Tags": "sparkles,camera",
        "Priority": "default",
    }
    return _send_ntfy_request(
        "PUT",
        f"{server}/{topic}",
        image_bytes,
        headers,
        timeout=25.0,
        label="ntfy-story",
        success_msg="Carte Story Velox envoyée sur le téléphone via ntfy.",
    )


def send_analytics_digest(title: str, body: str) -> bool:
    """Send daily Velox TikTok analytics digest to the user's phone via ntfy."""
    topic, server = _resolve_ntfy_target()
    if not topic or not (body or "").strip():
        return False

    headers = {
        "User-Agent": HTTP_HEADERS["User-Agent"],
        "Content-Type": "text/plain; charset=utf-8",
        "Title": _sanitize_http_header(title) or "Bilan Velox",
        "Tags": "chart_with_upwards_trend",
        "Priority": "default",
    }
    return _send_ntfy_request(
        "POST",
        f"{server}/{topic}",
        body.strip().encode("utf-8"),
        headers,
        timeout=15.0,
        label="ntfy-digest",
        success_msg="Bilan quotidien Velox envoyé sur le téléphone via ntfy.",
    )
