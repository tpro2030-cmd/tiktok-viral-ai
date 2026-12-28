"""TikTok Content Posting API v2 publisher with OAuth token refresh, Direct Post, and Inbox fallback."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from src.config import (
    GH_SECRETS_TOKEN,
    TIKTOK_ACCESS_TOKEN,
    TIKTOK_CLIENT_KEY,
    TIKTOK_CLIENT_SECRET,
    TIKTOK_PRIVACY_LEVEL,
    TIKTOK_REFRESH_TOKEN,
)
from src.http_retry import request_with_retry

logger = logging.getLogger(__name__)

TIKTOK_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
TIKTOK_DIRECT_POST_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
TIKTOK_INBOX_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
TIKTOK_STATUS_URL = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"
TIKTOK_USER_INFO_URL = "https://open.tiktokapis.com/v2/user/info/?fields=open_id,display_name"

SINGLE_CHUNK_MAX_BYTES = 64 * 1024 * 1024  # 64 MB
MULTI_CHUNK_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_CAPTION_CHARS = 2200
VALID_PRIVACY_LEVELS = frozenset(
    {"SELF_ONLY", "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR"}
)
TERMINAL_STATUSES = frozenset({"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX", "FAILED"})

_CACHED_ACCESS_TOKEN: str = ""
_CACHED_TOKEN_REFRESHED: bool = False


@dataclass
class PublishResult:
    """Outcome of the TikTok Content Posting v2 upload pipeline."""

    published: bool
    skipped: bool
    mode: str  # "direct_post" | "inbox_draft" | "skipped" | "failed"
    message: str
    publish_id: str = ""
    status: str = ""
    token_refreshed: bool = False


def _safe_json(resp) -> dict[str, Any]:
    if not resp.content:
        return {}
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _format_tiktok_error(resp, data: dict[str, Any]) -> str:
    err = data.get("error", {}) if isinstance(data.get("error"), dict) else {}
    code = err.get("code") or data.get("error") or ""
    msg = err.get("message") or data.get("error_description") or ""
    log_id = err.get("log_id") or ""
    parts = [f"HTTP {resp.status_code}"]
    if code and code != "ok":
        parts.append(f"code={code}")
    if msg:
        parts.append(str(msg))
    if log_id:
        parts.append(f"log_id={log_id}")
    return " | ".join(parts)


def _mask_ci_secret(value: str) -> None:
    """Ask GitHub Actions to mask a rotated secret value from all subsequent logs."""
    if value and os.getenv("GITHUB_ACTIONS", "").lower() == "true":
        sys.stdout.write(f"::add-mask::{value}\n")
        sys.stdout.flush()


def _persist_rotated_tokens_to_github(new_access: str, new_refresh: str | None) -> bool:
    """Persist refreshed TikTok OAuth tokens back into GitHub Actions Secrets via gh CLI."""
    _mask_ci_secret(new_access)
    if new_refresh:
        _mask_ci_secret(new_refresh)

    gh_token = (os.getenv("GH_SECRETS_TOKEN", "") or GH_SECRETS_TOKEN).strip()
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if not gh_token or not repo:
        if new_refresh:
            logger.warning(
                "GH_SECRETS_TOKEN absent — impossible de sauvegarder automatiquement les tokens TikTok rafraîchis dans GitHub Secrets."
            )
        return False

    if shutil.which("gh") is None:
        logger.warning("CLI 'gh' introuvable — impossible de sauvegarder automatiquement les tokens TikTok rafraîchis.")
        return False

    env = dict(os.environ)
    env["GH_TOKEN"] = gh_token
    updates: list[tuple[str, str]] = [("TIKTOK_ACCESS_TOKEN", new_access)]
    if new_refresh:
        updates.append(("TIKTOK_REFRESH_TOKEN", new_refresh))

    all_ok = True
    for secret_name, secret_val in updates:
        try:
            subprocess.run(
                ["gh", "secret", "set", secret_name, "-R", repo],
                input=secret_val,
                text=True,
                env=env,
                capture_output=True,
                timeout=30,
                check=True,
            )
            logger.info("Secret GitHub %s mis à jour automatiquement (rotation OAuth) ✅", secret_name)
        except subprocess.CalledProcessError as exc:
            logger.warning(
                "Échec mise à jour automatique du secret %s (CalledProcessError, exit=%s).",
                secret_name,
                exc.returncode,
            )
            all_ok = False
        except OSError as exc:
            logger.warning(
                "Échec mise à jour automatique du secret %s (%s).",
                secret_name,
                type(exc).__name__,
            )
            all_ok = False
    return all_ok


def refresh_access_token(
    client_key: str | None = None,
    client_secret: str | None = None,
    refresh_token: str | None = None,
) -> tuple[str | None, str | None]:
    """Refresh TikTok OAuth v2 access token using grant_type=refresh_token.

    Never logs client_secret, access_token, or refresh_token.
    """
    client_key = TIKTOK_CLIENT_KEY if client_key is None else client_key
    client_secret = TIKTOK_CLIENT_SECRET if client_secret is None else client_secret
    refresh_token = TIKTOK_REFRESH_TOKEN if refresh_token is None else refresh_token
    if not (client_key and client_secret and refresh_token):
        logger.info("Identifiants OAuth refresh incomplets : rafraîchissement de token ignoré.")
        return None, None

    logger.info("Rafraîchissement automatique du token OAuth TikTok (/v2/oauth/token/)...")
    try:
        resp = request_with_retry(
            "POST",
            TIKTOK_TOKEN_URL,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "client_key": client_key,
                "client_secret": client_secret,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            timeout=30,
            max_attempts=3,
            label="TikTok OAuth Refresh",
        )
        data = _safe_json(resp)
        new_access = str(data.get("access_token", "")).strip()
        new_refresh = str(data.get("refresh_token", "")).strip()
        expires_in = data.get("expires_in")
        if resp.status_code == 200 and new_access:
            global _CACHED_ACCESS_TOKEN, _CACHED_TOKEN_REFRESHED
            _CACHED_ACCESS_TOKEN = new_access
            _CACHED_TOKEN_REFRESHED = True
            logger.info("Token TikTok rafraîchi avec succès (expires_in=%ss).", expires_in)
            _persist_rotated_tokens_to_github(new_access, new_refresh or None)
            return new_access, (new_refresh or None)

        logger.warning("Échec du rafraîchissement OAuth TikTok : %s", _format_tiktok_error(resp, data))
        return None, None
    except Exception as exc:
        logger.warning("Exception lors du rafraîchissement OAuth TikTok : %s", exc)
        return None, None


def get_active_access_token(force_refresh: bool = False) -> tuple[str, bool]:
    """Return (access_token, was_refreshed), refreshing OAuth at most once per process."""
    global _CACHED_ACCESS_TOKEN, _CACHED_TOKEN_REFRESHED
    if _CACHED_ACCESS_TOKEN and not force_refresh:
        return _CACHED_ACCESS_TOKEN, _CACHED_TOKEN_REFRESHED
    refreshed_access, _new_refresh = refresh_access_token()
    if refreshed_access:
        _CACHED_ACCESS_TOKEN = refreshed_access
        _CACHED_TOKEN_REFRESHED = True
        return _CACHED_ACCESS_TOKEN, True
    return TIKTOK_ACCESS_TOKEN, False


def compute_chunk_plan(video_size: int) -> tuple[int, int, list[tuple[int, int]]]:
    """Return (chunk_size, total_chunk_count, byte_ranges) compatible with TikTok FILE_UPLOAD v2.

    TikTok expects each chunk except the final one to equal `chunk_size`; if the trailing remainder
    is smaller than 5 MB, it is merged into the preceding chunk.
    """
    if video_size <= 0:
        raise ValueError("La taille de la vidéo doit être positive.")
    if video_size <= SINGLE_CHUNK_MAX_BYTES:
        return video_size, 1, [(0, video_size - 1)]

    chunk_size = MULTI_CHUNK_SIZE_BYTES
    ranges: list[tuple[int, int]] = []
    start = 0
    while start < video_size:
        end = min(start + chunk_size, video_size) - 1
        ranges.append((start, end))
        start = end + 1

    # Merge tiny trailing chunk (< 5 MB) into the previous chunk per TikTok spec
    if len(ranges) >= 2 and (ranges[-1][1] - ranges[-1][0] + 1) < 5 * 1024 * 1024:
        prev_start, _ = ranges[-2]
        _, last_end = ranges[-1]
        ranges[-2] = (prev_start, last_end)
        ranges.pop()

    return chunk_size, len(ranges), ranges


def _upload_chunks(upload_url: str, video_path: Path, video_size: int, byte_ranges: list[tuple[int, int]]) -> None:
    total = len(byte_ranges)
    with video_path.open("rb") as fh:
        for idx, (start_byte, end_byte) in enumerate(byte_ranges, start=1):
            length = end_byte - start_byte + 1
            fh.seek(start_byte)
            blob = fh.read(length)
            put_headers = {
                "Content-Type": "video/mp4",
                "Content-Length": str(len(blob)),
                "Content-Range": f"bytes {start_byte}-{end_byte}/{video_size}",
            }
            logger.info("Upload TikTok chunk %d/%d (%d octets)...", idx, total, len(blob))
            put_resp = request_with_retry(
                "PUT",
                upload_url,
                headers=put_headers,
                data=blob,
                timeout=180,
                max_attempts=3,
                label=f"TikTok Upload Chunk {idx}/{total}",
            )
            if put_resp.status_code not in (200, 201, 206):
                raise RuntimeError(f"Upload chunk {idx}/{total} échoué (HTTP {put_resp.status_code}).")


def _init_direct_post(
    access_token: str,
    video_size: int,
    chunk_size: int,
    total_chunk_count: int,
    caption: str,
    privacy_level: str,
) -> tuple[bool, str, str, str]:
    """Initialize TikTok Direct Post (video.publish). Returns (ok, upload_url, publish_id, err_detail)."""
    effective_privacy = privacy_level if privacy_level in VALID_PRIVACY_LEVELS else "SELF_ONLY"
    payload = {
        "post_info": {
            "title": caption[:MAX_CAPTION_CHARS],
            "privacy_level": effective_privacy,
            "disable_duet": False,
            "disable_comment": False,
            "disable_stitch": False,
        },
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": video_size,
            "chunk_size": chunk_size,
            "total_chunk_count": total_chunk_count,
        },
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    logger.info("Tentative Direct Post TikTok (privacy_level=%s)...", effective_privacy)
    resp = request_with_retry(
        "POST",
        TIKTOK_DIRECT_POST_INIT_URL,
        headers=headers,
        json=payload,
        timeout=30,
        max_attempts=3,
        label="TikTok Direct Post Init",
    )
    data = _safe_json(resp)
    err_code = (data.get("error") or {}).get("code") if isinstance(data.get("error"), dict) else None
    if resp.status_code == 200 and err_code in (None, "ok"):
        inner = data.get("data") or {}
        upload_url = str(inner.get("upload_url", "")).strip()
        publish_id = str(inner.get("publish_id", "")).strip()
        if upload_url and publish_id:
            return True, upload_url, publish_id, ""
        return False, "", publish_id, "Réponse Direct Post incomplète (upload_url/publish_id manquant)."

    return False, "", "", _format_tiktok_error(resp, data)


def _init_inbox_draft(
    access_token: str,
    video_size: int,
    chunk_size: int,
    total_chunk_count: int,
) -> tuple[bool, str, str, str]:
    """Initialize TikTok Inbox Draft upload (video.upload fallback)."""
    payload = {
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": video_size,
            "chunk_size": chunk_size,
            "total_chunk_count": total_chunk_count,
        }
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    logger.info("Bascule fallback : envoi en brouillon Inbox TikTok (/v2/post/publish/inbox/video/init/)...")
    resp = request_with_retry(
        "POST",
        TIKTOK_INBOX_INIT_URL,
        headers=headers,
        json=payload,
        timeout=30,
        max_attempts=3,
        label="TikTok Inbox Init",
    )
    data = _safe_json(resp)
    err_code = (data.get("error") or {}).get("code") if isinstance(data.get("error"), dict) else None
    if resp.status_code == 200 and err_code in (None, "ok"):
        inner = data.get("data") or {}
        upload_url = str(inner.get("upload_url", "")).strip()
        publish_id = str(inner.get("publish_id", "")).strip()
        if upload_url and publish_id:
            return True, upload_url, publish_id, ""
        return False, "", publish_id, "Réponse Inbox Draft incomplète (upload_url/publish_id manquant)."

    return False, "", "", _format_tiktok_error(resp, data)


_NON_RETRYABLE_INBOX_MARKERS: tuple[str, ...] = (
    "spam_risk",
    "access_token_invalid",
    "scope_not_authorized",
    "unaudited_client",
    "invalid_param",
)


def _is_non_retryable_inbox_error(err: str) -> bool:
    """Return True for TikTok API errors where retrying immediately cannot succeed."""
    lower = (err or "").lower()
    return any(marker in lower for marker in _NON_RETRYABLE_INBOX_MARKERS)


def _poll_publish_status(
    access_token: str,
    publish_id: str,
    max_polls: int = 30,
    poll_interval_sec: float = 5.0,
) -> str:
    """Poll TikTok publish status endpoint and log progress/final state."""
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }
    last_status = "PROCESSING_UPLOAD"
    for attempt in range(1, max_polls + 1):
        try:
            resp = request_with_retry(
                "POST",
                TIKTOK_STATUS_URL,
                headers=headers,
                json={"publish_id": publish_id},
                timeout=20,
                max_attempts=2,
                label="TikTok Status Fetch",
            )
            data = _safe_json(resp)
            if resp.status_code != 200:
                logger.warning("Status fetch TikTok (essai %d/%d) : %s", attempt, max_polls, _format_tiktok_error(resp, data))
                break
            inner = data.get("data") or {}
            status = str(inner.get("status", "")).strip() or last_status
            fail_reason = str(inner.get("fail_reason", "")).strip()
            uploaded_bytes = inner.get("uploaded_bytes")
            post_ids = inner.get("publicaly_available_post_id")
            extras: list[str] = []
            if fail_reason:
                extras.append(f"fail_reason={fail_reason}")
            if uploaded_bytes is not None:
                extras.append(f"uploaded_bytes={uploaded_bytes}")
            if post_ids:
                extras.append(f"post_id={post_ids}")
            extra_str = f" ({', '.join(extras)})" if extras else ""
            last_status = status
            logger.info(
                "Statut TikTok (publish_id=%s, poll %d/%d) : %s%s",
                publish_id,
                attempt,
                max_polls,
                status,
                extra_str,
            )
            if status in TERMINAL_STATUSES:
                return status
        except Exception as exc:
            logger.warning("Erreur polling statut TikTok : %s", exc)
            break

        if attempt < max_polls:
            time.sleep(poll_interval_sec)

    return last_status


def publish_video(
    video_path: Path,
    caption: str = "",
    privacy_level: str = TIKTOK_PRIVACY_LEVEL,
) -> PublishResult:
    """Refresh OAuth token, publish via Direct Post (privacy_level), or fallback to Inbox Draft."""
    if not video_path.exists():
        msg = f"Fichier vidéo introuvable pour publication TikTok : {video_path}"
        logger.error(msg)
        return PublishResult(published=False, skipped=False, mode="failed", message=msg)

    # 1. Reuse in-process OAuth token (refreshed at most once per run to avoid double rotation)
    access_token, token_refreshed = get_active_access_token()

    if not access_token:
        msg = (
            "Aucun token TikTok valide disponible (ni refresh OAuth réussi ni TIKTOK_ACCESS_TOKEN défini). "
            "Publication ignorée — la vidéo reste disponible dans les Artifacts GitHub."
        )
        logger.warning(msg)
        return PublishResult(published=False, skipped=True, mode="skipped", message=msg)

    video_size = video_path.stat().st_size
    chunk_size, total_chunks, byte_ranges = compute_chunk_plan(video_size)

    # 2. Primary attempt: Direct Post (video.publish)
    direct_ok, upload_url, publish_id, direct_err = _init_direct_post(
        access_token=access_token,
        video_size=video_size,
        chunk_size=chunk_size,
        total_chunk_count=total_chunks,
        caption=caption,
        privacy_level=privacy_level,
    )
    if direct_ok:
        try:
            _upload_chunks(upload_url, video_path, video_size, byte_ranges)
            status = _poll_publish_status(access_token, publish_id)
            if status == "FAILED":
                msg = f"Direct Post TikTok échoué après upload (publish_id={publish_id}, status={status})."
                logger.error(msg)
                return PublishResult(
                    published=False,
                    skipped=False,
                    mode="direct_post",
                    publish_id=publish_id,
                    status=status,
                    token_refreshed=token_refreshed,
                    message=msg,
                )
            msg = (
                f"Direct Post TikTok envoyé avec succès "
                f"(publish_id={publish_id}, privacy={privacy_level}, status={status})."
            )
            logger.info(msg)
            return PublishResult(
                published=True,
                skipped=False,
                mode="direct_post",
                publish_id=publish_id,
                status=status,
                token_refreshed=token_refreshed,
                message=msg,
            )
        except Exception as exc:
            direct_err = f"Upload Direct Post échoué : {exc}"
            logger.warning("%s — tentative de fallback en brouillon Inbox.", direct_err)
    else:
        logger.warning("Direct Post TikTok refusé/indisponible (%s) — fallback vers Inbox Draft.", direct_err)

    # 3. Automatic fallback: Inbox Draft (video.upload) with 2-attempt retry & extended polling
    max_inbox_attempts = 2
    poll_limits = (30, 24)
    last_inbox_err = ""
    last_inbox_id = ""
    last_status = ""

    for attempt in range(1, max_inbox_attempts + 1):
        inbox_ok, inbox_url, inbox_id, inbox_err = _init_inbox_draft(
            access_token=access_token,
            video_size=video_size,
            chunk_size=chunk_size,
            total_chunk_count=total_chunks,
        )
        if not inbox_ok:
            last_inbox_err = inbox_err
            if _is_non_retryable_inbox_error(inbox_err) or attempt >= max_inbox_attempts:
                msg = f"Échec Direct Post ({direct_err}) ET échec Inbox Draft ({inbox_err})."
                logger.error(msg)
                return PublishResult(
                    published=False,
                    skipped=False,
                    mode="failed",
                    token_refreshed=token_refreshed,
                    message=msg,
                )
            logger.warning(
                "Inbox Draft init échoué (%s) — nouvelle tentative automatique (%d/%d)...",
                inbox_err,
                attempt + 1,
                max_inbox_attempts,
            )
            time.sleep(5)
            continue

        last_inbox_id = inbox_id
        try:
            _upload_chunks(inbox_url, video_path, video_size, byte_ranges)
            status = _poll_publish_status(
                access_token,
                inbox_id,
                max_polls=poll_limits[attempt - 1],
            )
            last_status = status
            if status in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"):
                msg = (
                    f"Vidéo confirmée dans TikTok Inbox "
                    f"(publish_id={inbox_id}, status={status}, tentative {attempt}/{max_inbox_attempts})."
                )
                logger.info(msg)
                return PublishResult(
                    published=True,
                    skipped=False,
                    mode="inbox_draft",
                    publish_id=inbox_id,
                    status=status,
                    token_refreshed=token_refreshed,
                    message=msg,
                )

            if status == "FAILED":
                if attempt < max_inbox_attempts:
                    logger.warning(
                        "Inbox Draft TikTok échoué (FAILED) après polling — nouvelle tentative automatique (%d/%d)...",
                        attempt + 1,
                        max_inbox_attempts,
                    )
                    time.sleep(5)
                    continue
                msg = f"Inbox Draft TikTok échoué après upload (publish_id={inbox_id}, status={status})."
                logger.error(msg)
                return PublishResult(
                    published=False,
                    skipped=False,
                    mode="inbox_draft",
                    publish_id=inbox_id,
                    status=status,
                    token_refreshed=token_refreshed,
                    message=msg,
                )

            # Upload 100% received by TikTok; retrying PROCESSING_UPLOAD would send a duplicate draft and burn 24h quota
            msg = (
                f"Upload 100% reçu par TikTok (publish_id={inbox_id}, status={status}) : "
                f"traitement en cours côté serveurs TikTok, pas de doublon envoyé."
            )
            logger.warning(msg)
            return PublishResult(
                published=True,
                skipped=False,
                mode="inbox_draft",
                publish_id=inbox_id,
                status=status,
                token_refreshed=token_refreshed,
                message=msg,
            )
        except Exception as exc:
            last_inbox_err = str(exc)
            if attempt < max_inbox_attempts:
                logger.warning(
                    "Erreur upload Inbox Draft TikTok (tentative %d/%d, publish_id=%s) : %s — nouvel essai...",
                    attempt,
                    max_inbox_attempts,
                    inbox_id,
                    exc,
                )
                time.sleep(5)
                continue
            msg = f"Échec upload Inbox Draft TikTok (publish_id={inbox_id}) : {exc}"
            logger.error(msg)
            return PublishResult(
                published=False,
                skipped=False,
                mode="failed",
                publish_id=inbox_id,
                token_refreshed=token_refreshed,
                message=msg,
            )

    # Defensive fallback (loop always returns)
    msg = f"Échec Inbox Draft TikTok ({last_inbox_err or last_status})."
    return PublishResult(
        published=False,
        skipped=False,
        mode="failed",
        publish_id=last_inbox_id,
        status=last_status,
        token_refreshed=token_refreshed,
        message=msg,
    )


def _check_token_format(name: str, value: str, *, is_access_token: bool = False) -> list[str]:
    """Return non-sensitive formatting warnings for a TikTok OAuth token."""
    warnings: list[str] = []
    if not value:
        return warnings
    if value.lower().startswith("bearer "):
        warnings.append(f"{name} commence par 'Bearer ' : retirez le préfixe 'Bearer ' dans le secret GitHub.")
    if any(ch in value for ch in ('"', "'", "\n", "\r", " ", "\t")):
        warnings.append(f"{name} contient des guillemets ou espaces : collez uniquement la valeur brute du token.")
    if is_access_token and value.startswith("clt."):
        warnings.append(
            f"{name} ressemble à un Client Access Token ('clt.'). TikTok Content Posting exige un User Access Token OAuth ('act.') !"
        )
    return warnings


def diagnose_tiktok_credentials(publish_id: str = "") -> int:
    """Safely inspect TikTok OAuth secrets, test token refresh, /v2/user/info/, and optional publish_id."""
    logger.info("=== DIAGNOSTIC TIKTOK OAUTH v2 ===")
    status_items = [
        ("TIKTOK_CLIENT_KEY", TIKTOK_CLIENT_KEY),
        ("TIKTOK_CLIENT_SECRET", TIKTOK_CLIENT_SECRET),
        ("TIKTOK_ACCESS_TOKEN", TIKTOK_ACCESS_TOKEN),
        ("TIKTOK_REFRESH_TOKEN", TIKTOK_REFRESH_TOKEN),
    ]
    for name, val in status_items:
        logger.info("  Secret %-22s : %s", name, "OK (configuré)" if val else "MANQUANT")
    gh_secrets_val = (os.getenv("GH_SECRETS_TOKEN", "") or GH_SECRETS_TOKEN).strip()
    logger.info(
        "  Secret %-22s : %s",
        "GH_SECRETS_TOKEN",
        "OK (rotation auto activée ✅)"
        if gh_secrets_val
        else "ABSENT (⚠️ les refresh tokens tournés ne seront pas sauvegardés)",
    )

    for warn in _check_token_format("TIKTOK_ACCESS_TOKEN", TIKTOK_ACCESS_TOKEN, is_access_token=True):
        logger.warning("  ⚠ %s", warn)
    for warn in _check_token_format("TIKTOK_REFRESH_TOKEN", TIKTOK_REFRESH_TOKEN):
        logger.warning("  ⚠ %s", warn)

    refreshed_access, _new_refresh = refresh_access_token()
    active_token = refreshed_access or TIKTOK_ACCESS_TOKEN
    if refreshed_access:
        logger.info("  Refresh OAuth v2          : RÉUSSI ✅")
    elif TIKTOK_REFRESH_TOKEN and TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET:
        logger.error("  Refresh OAuth v2          : ÉCHOUÉ ❌ (vérifiez client_key, client_secret et refresh_token)")
    else:
        logger.warning("  Refresh OAuth v2          : IGNORÉ (secret(s) manquant(s))")

    if not active_token:
        logger.error("  Résultat final            : AUCUN access_token utilisable ❌")
        return 1

    ok = False
    try:
        resp = request_with_retry(
            "GET",
            TIKTOK_USER_INFO_URL,
            headers={"Authorization": f"Bearer {active_token}"},
            timeout=20,
            max_attempts=2,
            label="TikTok User Info Check",
        )
        data = _safe_json(resp)
        err_code = (data.get("error") or {}).get("code") if isinstance(data.get("error"), dict) else None
        if resp.status_code == 200 and err_code in (None, "ok"):
            user_info = ((data.get("data") or {}).get("user") or {})
            display_name = str(user_info.get("display_name", "")).strip() or "(nom non exposé)"
            logger.info("  Test /v2/user/info/       : VALIDÉ ✅ (compte : %s)", display_name)
            ok = True
        elif err_code == "scope_not_authorized":
            err_text = _format_tiktok_error(resp, data)
            logger.info(
                "  Test /v2/user/info/       : token reconnu par TikTok (scope user.info.basic absent : %s) ✅",
                err_text,
            )
            ok = True
        else:
            err_text = _format_tiktok_error(resp, data)
            logger.error("  Test /v2/user/info/       : REFUSÉ ❌ (%s)", err_text)
    except Exception as exc:
        logger.error("  Test /v2/user/info/       : ERREUR RÉSEAU ❌ (%s)", exc)

    if ok and publish_id.strip():
        pid = publish_id.strip()
        logger.info("=== VÉRIFICATION STATUT PUBLISH_ID : %s ===", pid)
        try:
            st_resp = request_with_retry(
                "POST",
                TIKTOK_STATUS_URL,
                headers={
                    "Authorization": f"Bearer {active_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                },
                json={"publish_id": pid},
                timeout=20,
                max_attempts=2,
                label="TikTok Status Fetch",
            )
            st_data = _safe_json(st_resp)
            if st_resp.status_code != 200:
                logger.error("  Status fetch échoué : %s", _format_tiktok_error(st_resp, st_data))
                return 1
            inner = st_data.get("data") or {}
            logger.info("  Réponse TikTok status data : %s", inner)
            if str(inner.get("status", "")).upper() == "FAILED":
                return 1
        except Exception as exc:
            logger.error("  Erreur status fetch : %s", exc)
            return 1

    return 0 if ok else 1


def exchange_authorization_code(
    raw_code: str,
    redirect_uri: str = "https://github.com/tpro2030-cmd/tiktok-viral-ai",
) -> int:
    """Exchange a TikTok OAuth v2 authorization code and persist both tokens to GitHub Secrets."""
    raw = (raw_code or "").strip()
    decoded = unquote(raw)
    _mask_ci_secret(raw)
    if decoded != raw:
        _mask_ci_secret(decoded)

    if not (TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET and decoded):
        logger.error("TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET ou auth_code manquant pour l'échange OAuth.")
        return 1

    logger.info("Échange du code OAuth TikTok (/v2/oauth/token/, grant_type=authorization_code)...")
    try:
        resp = request_with_retry(
            "POST",
            TIKTOK_TOKEN_URL,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "client_key": TIKTOK_CLIENT_KEY,
                "client_secret": TIKTOK_CLIENT_SECRET,
                "code": decoded,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri.strip(),
            },
            timeout=30,
            max_attempts=2,
            label="TikTok OAuth Code Exchange",
        )
        data = _safe_json(resp)
        new_access = str(data.get("access_token", "")).strip()
        new_refresh = str(data.get("refresh_token", "")).strip()
        if resp.status_code == 200 and new_access and new_refresh:
            logger.info(
                "Échange OAuth TikTok réussi ✅ (expires_in=%ss, refresh_expires_in=%ss, scope=%s)",
                data.get("expires_in"),
                data.get("refresh_expires_in"),
                data.get("scope"),
            )
            saved = _persist_rotated_tokens_to_github(new_access, new_refresh)
            return 0 if saved else 1

        logger.error("Échec échange OAuth TikTok : %s", _format_tiktok_error(resp, data))
        return 1
    except Exception as exc:
        logger.error("Exception lors de l'échange OAuth TikTok : %s", type(exc).__name__)
        return 1


if __name__ == "__main__":
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    parser = argparse.ArgumentParser(description="TikTok Publisher v2 — diagnostic OAuth")
    parser.add_argument("--check", action="store_true", help="Vérifie les secrets TikTok OAuth v2 sans rien publier.")
    parser.add_argument("--publish-id", type=str, default="", help="Interroge le statut d'un publish_id TikTok existant.")
    parser.add_argument("--exchange-code", type=str, default="", help="Échange un code OAuth et sauvegarde les tokens dans GitHub Secrets.")
    parser.add_argument(
        "--redirect-uri",
        type=str,
        default="https://github.com/tpro2030-cmd/tiktok-viral-ai",
        help="Redirect URI utilisée lors de l'autorisation OAuth TikTok.",
    )
    args = parser.parse_args()
    if args.exchange_code:
        sys.exit(exchange_authorization_code(args.exchange_code, redirect_uri=args.redirect_uri))
    if args.check:
        sys.exit(diagnose_tiktok_credentials(publish_id=args.publish_id))
    parser.print_help()
    sys.exit(0)

