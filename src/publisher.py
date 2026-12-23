"""Optional TikTok publishing via the official Content Posting API (inbox upload)."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path

import requests

from src.config import TIKTOK_ACCESS_TOKEN

logger = logging.getLogger(__name__)

TIKTOK_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
SINGLE_CHUNK_MAX_BYTES = 64 * 1024 * 1024  # 64 MB
MULTI_CHUNK_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB


@dataclass
class PublishResult:
    """Outcome of the optional TikTok upload step."""

    published: bool
    skipped: bool
    message: str
    publish_id: str = ""


def _compute_chunk_params(video_size: int) -> tuple[int, int]:
    """Return (chunk_size, total_chunk_count) accepted by TikTok FILE_UPLOAD API."""
    if video_size <= SINGLE_CHUNK_MAX_BYTES:
        return video_size, 1
    chunk_size = MULTI_CHUNK_SIZE_BYTES
    total_chunks = math.ceil(video_size / chunk_size)
    return chunk_size, total_chunks


def publish_video(video_path: Path, title: str = "") -> PublishResult:
    """Upload a video to TikTok inbox if TIKTOK_ACCESS_TOKEN is configured."""
    token = TIKTOK_ACCESS_TOKEN
    if not token:
        msg = (
            "TIKTOK_ACCESS_TOKEN non configuré : publication automatique ignorée. "
            "Les vidéos (.mp4), couvertures (.png) et descriptions (.txt) sont prêtes "
            "dans les Artifacts GitHub Actions."
        )
        logger.info(msg)
        return PublishResult(published=False, skipped=True, message=msg)

    if not video_path.exists():
        msg = f"Fichier vidéo introuvable pour publication TikTok : {video_path}"
        logger.error(msg)
        return PublishResult(published=False, skipped=False, message=msg)

    video_size = video_path.stat().st_size
    chunk_size, total_chunk_count = _compute_chunk_params(video_size)
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    payload = {
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": video_size,
            "chunk_size": chunk_size,
            "total_chunk_count": total_chunk_count,
        }
    }

    try:
        logger.info("Initialisation de l'upload TikTok Inbox pour %s (%s)...", video_path.name, title or "sans titre")
        init_resp = requests.post(TIKTOK_INIT_URL, headers=headers, json=payload, timeout=30)
        init_data = init_resp.json() if init_resp.content else {}
        if init_resp.status_code != 200 or init_data.get("error", {}).get("code") not in (None, "ok"):
            err_msg = init_data.get("error", {}).get("message") or f"HTTP {init_resp.status_code}"
            msg = f"Échec init TikTok API : {err_msg}"
            logger.error(msg)
            return PublishResult(published=False, skipped=False, message=msg)

        data = init_data.get("data", {})
        upload_url = str(data.get("upload_url", "")).strip()
        publish_id = str(data.get("publish_id", "")).strip()
        if not upload_url:
            msg = "Réponse TikTok API incomplète (upload_url manquant)."
            logger.error(msg)
            return PublishResult(published=False, skipped=False, message=msg)

        # Upload MP4 in one or more sequential chunks
        with video_path.open("rb") as fh:
            for idx in range(total_chunk_count):
                start_byte = idx * chunk_size
                blob = fh.read(chunk_size)
                end_byte = start_byte + len(blob) - 1
                put_headers = {
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(blob)),
                    "Content-Range": f"bytes {start_byte}-{end_byte}/{video_size}",
                }
                put_resp = requests.put(upload_url, headers=put_headers, data=blob, timeout=180)
                if put_resp.status_code not in (200, 201, 206):
                    msg = f"Échec upload chunk {idx + 1}/{total_chunk_count} TikTok (HTTP {put_resp.status_code})."
                    logger.error(msg)
                    return PublishResult(published=False, skipped=False, message=msg, publish_id=publish_id)

        msg = f"Vidéo envoyée dans la boîte de réception TikTok (publish_id={publish_id})."
        logger.info(msg)
        return PublishResult(published=True, skipped=False, message=msg, publish_id=publish_id)
    except Exception as exc:
        msg = f"Erreur lors de la publication TikTok : {exc}"
        logger.error(msg)
        return PublishResult(published=False, skipped=False, message=msg)
