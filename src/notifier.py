"""Push notification helper for Velox — sends ready-to-copy TikTok captions via ntfy."""

from __future__ import annotations

import logging
import os
import re
import time
import unicodedata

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

    topic = (os.getenv("NTFY_TOPIC", "") or NTFY_TOPIC).strip()
    server = (os.getenv("NTFY_SERVER", "") or NTFY_SERVER).strip().rstrip("/") or "https://ntfy.sh"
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
    url = f"{server}/{topic}"
    payload = body.encode("utf-8")

    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        try:
            resp = requests.post(url, data=payload, headers=headers, timeout=15.0)
        except Exception as exc:
            if attempt >= max_attempts:
                logger.warning("Échec notification push téléphone (%s).", type(exc).__name__)
                return False
            delay = 1.5 * (2 ** (attempt - 1))
            logger.warning(
                "[ntfy-push] Erreur réseau (%s, tentative %d/%d) — nouvel essai dans %.1fs",
                type(exc).__name__,
                attempt,
                max_attempts,
                delay,
            )
            time.sleep(delay)
            continue

        if 200 <= resp.status_code < 300:
            logger.info("Notification push téléphone envoyée avec succès (description + hashtags prêts à copier).")
            return True

        if resp.status_code in RETRYABLE_STATUS_CODES and attempt < max_attempts:
            delay = 1.5 * (2 ** (attempt - 1))
            logger.warning(
                "[ntfy-push] HTTP %d (tentative %d/%d) — nouvel essai dans %.1fs",
                resp.status_code,
                attempt,
                max_attempts,
                delay,
            )
            time.sleep(delay)
            continue

        logger.warning("Échec notification push téléphone (HTTP %d).", resp.status_code)
        return False

    return False
