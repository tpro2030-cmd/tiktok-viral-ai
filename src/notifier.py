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
    topic, server = _resolve_ntfy_target()
    if not topic:
        logger.info("Notification téléphone ignorée (NTFY_TOPIC non configuré).")
        return False

    body = format_tiktok_caption(description, hashtags)
    if not body:
        logger.warning("Notification téléphone ignorée (description et hashtags vides).")
        return False

    confirmed_tiktok = any(tok in (publish_note or "") for tok in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"))
    label_title = cover_title or title
    if confirmed_tiktok:
        header_title = _sanitize_http_header(f"Velox OK TikTok ({duration_sec:.0f}s) - {label_title}")
    else:
        header_title = _sanitize_http_header(f"Velox (lien GitHub) ({duration_sec:.0f}s) - {label_title}")

    headers = {
        "User-Agent": HTTP_HEADERS["User-Agent"],
        "Content-Type": "text/plain; charset=utf-8",
        "Title": header_title or "Velox pret",
        "Tags": "clapper,sparkles",
        "Priority": "default",
    }
    if not confirmed_tiktok:
        repo = os.getenv("GITHUB_REPOSITORY", "").strip()
        run_id = os.getenv("GITHUB_RUN_ID", "").strip()
        if repo and run_id:
            headers["Actions"] = f"view, Ouvrir Video GitHub, https://github.com/{repo}/actions/runs/{run_id}"

    return _send_ntfy_request(
        "POST",
        f"{server}/{topic}",
        body.encode("utf-8"),
        headers,
        timeout=15.0,
        label="ntfy-push",
        success_msg="Notification push téléphone envoyée avec succès (description + hashtags prêts à copier).",
    )


def _safe_image_filename(raw_name: str, max_len: int = 60) -> str:
    """Sanitize attachment filename while preserving the file extension (.jpg/.png)."""
    base = _sanitize_http_header(raw_name, max_len=160)
    if not base:
        return "velox_story.jpg"
    if len(base) <= max_len:
        return base
    p = Path(base)
    ext = p.suffix[:8] if p.suffix else ".jpg"
    keep = max(4, max_len - len(ext))
    return f"{p.stem[:keep]}{ext}"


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

    filename = _safe_image_filename(image_path.name, max_len=60)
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


def send_breakout_alert(title: str, body: str) -> bool:
    """Send high-priority ntfy alert when a video hits 500 or 1 000 views."""
    topic, server = _resolve_ntfy_target()
    if not topic or not (body or "").strip():
        return False

    headers = {
        "User-Agent": HTTP_HEADERS["User-Agent"],
        "Content-Type": "text/plain; charset=utf-8",
        "Title": _sanitize_http_header(title) or "Cap viral Velox atteint !",
        "Tags": "fire,rocket",
        "Priority": "high",
    }
    return _send_ntfy_request(
        "POST",
        f"{server}/{topic}",
        body.strip().encode("utf-8"),
        headers,
        timeout=15.0,
        label="ntfy-breakout",
        success_msg="Alerte cap viral Velox envoyée sur le téléphone via ntfy.",
    )


def send_story_link_notification(
    filename: str,
    cover_title: str,
    story_question: str,
    repo: str = "",
) -> bool:
    """Send a Story Quiz notification with inline preview + 1-tap HD gallery download button."""
    topic, server = _resolve_ntfy_target()
    clean_name = (filename or "").strip()
    if not topic or not clean_name:
        logger.info("Envoi lien Story ignoré (NTFY_TOPIC ou nom de fichier absent).")
        return False

    repo_slug = (repo or os.getenv("GITHUB_REPOSITORY", "") or "tpro2030-cmd/tiktok-viral-ai").strip()
    if "/" in repo_slug:
        owner, repo_name = repo_slug.split("/", 1)
    else:
        owner, repo_name = "tpro2030-cmd", "tiktok-viral-ai"

    raw_url = f"https://raw.githubusercontent.com/{owner}/{repo_name}/main/docs/stories/{clean_name}"
    page_url = f"https://{owner}.github.io/{repo_name}/story.html?f={clean_name}"

    body = (
        "Appuie sur « Telecharger HD » pour enregistrer l'image directement dans ta galerie "
        f"(sans screen) !\n\nQuestion Story : {(story_question or '').strip()}"
    ).strip()

    headers = {
        "User-Agent": HTTP_HEADERS["User-Agent"],
        "Content-Type": "text/plain; charset=utf-8",
        "Title": _sanitize_http_header(f"Story Velox prete - {cover_title}") or "Story Velox prete",
        "Attach": raw_url,
        "Filename": _safe_image_filename(clean_name, max_len=60),
        "Click": page_url,
        "Actions": f"view, Telecharger HD, {page_url}, clear=false; view, Ouvrir image, {raw_url}, clear=false",
        "Tags": "sparkles,camera",
        "Priority": "default",
    }
    return _send_ntfy_request(
        "POST",
        f"{server}/{topic}",
        body.encode("utf-8"),
        headers,
        timeout=15.0,
        label="ntfy-story-link",
        success_msg="Carte Story Velox (bouton Telecharger HD) envoyée via ntfy.",
    )


def _cli() -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Velox ntfy notification CLI")
    parser.add_argument(
        "--send-pending-story",
        type=str,
        default="",
        help="Chemin vers pending_story_push.json à envoyer après git push.",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s", datefmt="%H:%M:%S")

    if not args.send_pending_story:
        return 0

    queue_path = Path(args.send_pending_story)
    if not queue_path.exists():
        logger.info("Aucun fichier pending story trouvé (%s).", queue_path)
        return 0

    try:
        raw = json.loads(queue_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Impossible de lire %s (%s).", queue_path, type(exc).__name__)
        return 0

    items = [raw] if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    for item in items:
        if not isinstance(item, dict):
            continue
        send_story_link_notification(
            filename=str(item.get("filename", "")),
            cover_title=str(item.get("cover_title", "")),
            story_question=str(item.get("story_question", "")),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
