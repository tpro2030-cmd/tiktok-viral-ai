"""TikTok Display API analytics sync, AI self-optimization brief, and daily digest builder."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import ANALYTICS_FILE, HISTORY_FILE
from src.http_retry import request_with_retry
from src.publisher import get_active_access_token
from src.topic_selector import load_history

logger = logging.getLogger(__name__)

TIKTOK_USER_STATS_URL = (
    "https://open.tiktokapis.com/v2/user/info/"
    "?fields=open_id,display_name,follower_count,following_count,likes_count,video_count"
)
TIKTOK_VIDEO_LIST_URL = (
    "https://open.tiktokapis.com/v2/video/list/"
    "?fields=id,title,video_description,duration,create_time,view_count,like_count,comment_count,share_count"
)

_SCOPE_ERROR_CODES = frozenset(
    {"scope_not_authorized", "access_token_invalid", "invalid_token", "invalid_grant"}
)
_MATCH_STOPWORDS = frozenset(
    {
        "les",
        "des",
        "une",
        "est",
        "que",
        "qui",
        "dans",
        "pour",
        "sur",
        "par",
        "plus",
        "avec",
        "cette",
        "tout",
        "tous",
        "comme",
        "mais",
        "pas",
        "velox",
        "secret",
        "video",
        "pourtoi",
        "foryou",
        "viral",
    }
)


def _default_analytics() -> dict[str, Any]:
    return {
        "updated_at": "",
        "stats_scope_ready": False,
        "last_digest_date": "",
        "account": {},
        "snapshots": [],
        "videos": [],
    }


def load_analytics(path: Path = ANALYTICS_FILE) -> dict[str, Any]:
    """Load persisted TikTok analytics JSON safely."""
    if not path.exists():
        return _default_analytics()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            base = _default_analytics()
            base.update(raw)
            if not isinstance(base.get("account"), dict):
                base["account"] = {}
            if not isinstance(base.get("snapshots"), list):
                base["snapshots"] = []
            if not isinstance(base.get("videos"), list):
                base["videos"] = []
            return base
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Impossible de lire %s (%s). Données vides utilisées.", path, exc)
    return _default_analytics()


def save_analytics(data: dict[str, Any], path: Path = ANALYTICS_FILE) -> None:
    """Persist TikTok analytics JSON cleanly."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _compute_video_score(v: dict[str, Any]) -> tuple[float, float]:
    """Compute composite retention/engagement score and engagement rate."""
    views = max(0, _safe_int(v.get("view_count")))
    likes = max(0, _safe_int(v.get("like_count")))
    comments = max(0, _safe_int(v.get("comment_count")))
    shares = max(0, _safe_int(v.get("share_count")))
    score = views + likes * 12 + comments * 40 + shares * 60
    eng_rate = (likes + comments * 2 + shares * 3) / max(views, 1)
    return (round(float(score), 2), round(float(eng_rate), 4))


def _tokenize_ascii(text: str) -> set[str]:
    norm = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()
    tokens = re.findall(r"[a-z0-9]{3,}", norm)
    return {t for t in tokens if t not in _MATCH_STOPWORDS}


def _match_history_meta(title_text: str, history: list[dict[str, Any]]) -> tuple[str, str]:
    """Infer (category, format_id) by matching TikTok video text against history.json entries."""
    video_tokens = _tokenize_ascii(title_text)
    if not video_tokens:
        return "", ""
    best_cat = ""
    best_fmt = ""
    best_overlap = 0
    for entry in history:
        if not isinstance(entry, dict):
            continue
        hist_tokens = _tokenize_ascii(f"{entry.get('title', '')} {entry.get('slug', '')}")
        overlap = len(video_tokens & hist_tokens)
        if overlap >= 2 and overlap > best_overlap:
            best_overlap = overlap
            best_cat = str(entry.get("category", "")).strip()
            best_fmt = str(entry.get("format_id", "")).strip().lower()
    return best_cat, best_fmt


def _match_category(title_text: str, history: list[dict[str, Any]]) -> str:
    """Infer Velox editorial category by matching video text against history.json entries."""
    cat, _fmt = _match_history_meta(title_text, history)
    return cat


def _safe_json(resp: Any) -> dict[str, Any]:
    try:
        parsed = resp.json()
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _extract_error_code(payload: dict[str, Any]) -> str:
    err = payload.get("error")
    if isinstance(err, dict):
        return str(err.get("code", "")).strip().lower()
    return str(err or "").strip().lower()


def sync_tiktok_analytics(
    analytics_path: Path = ANALYTICS_FILE,
    history_path: Path = HISTORY_FILE,
) -> dict[str, Any]:
    """Fetch TikTok Display API account and video metrics, never breaking the pipeline."""
    data = load_analytics(analytics_path)
    if not isinstance(data.get("alerted_milestones"), list):
        data["alerted_milestones"] = []
    try:
        access_token, _refreshed = get_active_access_token()
    except Exception as exc:
        logger.warning("Impossible de récupérer le token TikTok pour les stats (%s).", type(exc).__name__)
        return data

    if not access_token:
        logger.info("Suivi stats TikTok ignoré (aucun access token disponible).")
        return data

    headers = {"Authorization": f"Bearer {access_token}"}
    scope_missing_msg = (
        "Permissions Display API (`video.list` / `user.info.stats`) pas encore activées "
        "sur le token — suivi stats en attente."
    )

    try:
        user_resp = request_with_retry(
            "GET",
            TIKTOK_USER_STATS_URL,
            headers=headers,
            timeout=25.0,
            max_attempts=2,
            label="TikTok Display API",
        )
        user_json = _safe_json(user_resp)
        user_err = _extract_error_code(user_json)
        if user_resp.status_code in (401, 403) or user_err in _SCOPE_ERROR_CODES:
            logger.info(scope_missing_msg)
            data["stats_scope_ready"] = False
            save_analytics(data, analytics_path)
            return data

        video_resp = request_with_retry(
            "POST",
            TIKTOK_VIDEO_LIST_URL,
            headers={**headers, "Content-Type": "application/json"},
            json={"max_count": 20},
            timeout=25.0,
            max_attempts=2,
            label="TikTok Display API",
        )
        video_json = _safe_json(video_resp)
        video_err = _extract_error_code(video_json)
        if video_resp.status_code in (401, 403) or video_err in _SCOPE_ERROR_CODES:
            logger.info(scope_missing_msg)
            data["stats_scope_ready"] = False
            save_analytics(data, analytics_path)
            return data

        if user_resp.status_code != 200 or video_resp.status_code != 200:
            logger.warning(
                "Synchro Display API incomplète (user HTTP %d, video HTTP %d) — pipeline poursuivi.",
                user_resp.status_code,
                video_resp.status_code,
            )
            return data

        raw_user = user_json.get("data", {}).get("user", {})
        raw_videos = video_json.get("data", {}).get("videos")
        if not isinstance(raw_videos, list):
            logger.info(scope_missing_msg)
            data["stats_scope_ready"] = False
            save_analytics(data, analytics_path)
            return data

        history = load_history(history_path)
        videos: list[dict[str, Any]] = []
        for rv in raw_videos:
            if not isinstance(rv, dict):
                continue
            raw_title = str(rv.get("title") or "").strip()
            raw_desc = str(rv.get("video_description") or "").strip()
            display_title = (raw_title or raw_desc or "Vidéo Velox")[:120]
            duration = _safe_int(rv.get("duration"))
            score, eng_rate = _compute_video_score(rv)
            category, format_id = _match_history_meta(f"{raw_title} {raw_desc}", history)
            videos.append(
                {
                    "id": str(rv.get("id", "")).strip(),
                    "title": display_title,
                    "duration": duration,
                    "bucket": "short" if duration < 55 else "long",
                    "create_time": _safe_int(rv.get("create_time")),
                    "view_count": _safe_int(rv.get("view_count")),
                    "like_count": _safe_int(rv.get("like_count")),
                    "comment_count": _safe_int(rv.get("comment_count")),
                    "share_count": _safe_int(rv.get("share_count")),
                    "score": score,
                    "engagement_rate": eng_rate,
                    "category": category,
                    "format_id": format_id,
                }
            )
        videos.sort(key=lambda item: float(item.get("score", 0.0)), reverse=True)

        account = {
            "display_name": str(raw_user.get("display_name", "Velox")).strip() or "Velox",
            "follower_count": _safe_int(raw_user.get("follower_count")),
            "following_count": _safe_int(raw_user.get("following_count")),
            "likes_count": _safe_int(raw_user.get("likes_count")),
            "video_count": _safe_int(raw_user.get("video_count")),
        }

        avg_views = (
            round(sum(v["view_count"] for v in videos) / len(videos), 1) if videos else 0.0
        )
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        snapshots = [
            s for s in data.get("snapshots", []) if isinstance(s, dict) and s.get("date") != today_str
        ]
        snapshots.append(
            {
                "date": today_str,
                "followers": account["follower_count"],
                "likes_total": account["likes_count"],
                "video_count": account["video_count"],
                "avg_views": avg_views,
            }
        )
        snapshots.sort(key=lambda s: str(s.get("date", "")))
        snapshots = snapshots[-90:]

        data["stats_scope_ready"] = True
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
        data["account"] = account
        data["videos"] = videos
        data["snapshots"] = snapshots

        # Update Viral Lab format leaderboard & explore/lock_in mode
        from src.format_lab import BREAKOUT_VIEW_THRESHOLD, summarize_format_leaderboard

        leaderboard = summarize_format_leaderboard(data, history)
        data["format_leaderboard"] = leaderboard
        data["lab_mode"] = (
            "lock_in"
            if any(row.get("max_views", 0) >= BREAKOUT_VIEW_THRESHOLD for row in leaderboard.values())
            else "explore"
        )
        save_analytics(data, analytics_path)

        top_views = max((v["view_count"] for v in videos), default=0)
        logger.info(
            "Stats TikTok synchronisées : %d abonnés | %d vidéos suivies | top=%d vues | lab=%s",
            account["follower_count"],
            len(videos),
            top_views,
            data["lab_mode"],
        )
    except Exception as exc:
        logger.warning("Erreur synchro stats TikTok (%s) — pipeline poursuivi.", type(exc).__name__)

    return data


def build_optimization_brief(analytics_path: Path = ANALYTICS_FILE) -> dict[str, Any]:
    """Build a compact French performance brief for Gemini topic selection & scriptwriting."""
    empty = {
        "has_data": False,
        "prompt_block": "",
        "preferred_categories": [],
        "summary_line": "",
    }
    data = load_analytics(analytics_path)
    if not data.get("stats_scope_ready"):
        return empty

    viewed_videos = [
        v for v in data.get("videos", []) if isinstance(v, dict) and _safe_int(v.get("view_count")) > 0
    ]
    if len(viewed_videos) < 2:
        return empty

    ranked = sorted(viewed_videos, key=lambda v: float(v.get("score", 0.0)), reverse=True)
    top_videos = ranked[:3]

    # Bottom performers among established videos (oldest first when tied)
    established = sorted(
        viewed_videos,
        key=lambda v: (_safe_int(v.get("view_count")), _safe_int(v.get("create_time"))),
    )
    top_ids = {v.get("id") for v in top_videos}
    bottom_videos = [v for v in established if v.get("id") not in top_ids][:2]

    cat_scores: dict[str, list[float]] = {}
    for v in viewed_videos:
        cat = str(v.get("category", "")).strip()
        if cat:
            cat_scores.setdefault(cat, []).append(float(v.get("score", 0.0)))
    cat_avgs = sorted(
        ((cat, sum(vals) / len(vals)) for cat, vals in cat_scores.items()),
        key=lambda item: item[1],
        reverse=True,
    )
    preferred_categories = [cat for cat, _ in cat_avgs[:2]]

    short_views = [_safe_int(v.get("view_count")) for v in viewed_videos if v.get("bucket") == "short"]
    long_views = [_safe_int(v.get("view_count")) for v in viewed_videos if v.get("bucket") == "long"]
    format_line = ""
    if short_views and long_views:
        s_avg = sum(short_views) / len(short_views)
        l_avg = sum(long_views) / len(long_views)
        leader = "court (<55s)" if s_avg >= l_avg else "long (>=55s)"
        format_line = f"- Format gagnant : {leader} (court={s_avg:.0f} vues moy., long={l_avg:.0f} vues moy.)"
    elif short_views:
        format_line = f"- Format court (<55s) : {sum(short_views) / len(short_views):.0f} vues moy."
    elif long_views:
        format_line = f"- Format long (>=55s) : {sum(long_views) / len(long_views):.0f} vues moy."

    lines = ["RETOUR PERFORMANCE RÉEL (@velox.fr) — UTILISE CES DONNÉES POUR OPTIMISER :"]
    lines.append("- Tops à reproduire (style, rythme, curiosité) :")
    for v in top_videos:
        t = str(v.get("title", ""))[:62]
        lines.append(
            f"  * {t} ({_safe_int(v.get('view_count'))} vues, {_safe_int(v.get('like_count'))} likes, "
            f"{_safe_int(v.get('share_count'))} partages)"
        )
    if preferred_categories:
        lines.append(f"- Niches les plus performantes : {', '.join(preferred_categories)}")
    if format_line:
        lines.append(format_line)
    if bottom_videos:
        avoid_titles = " | ".join(str(v.get("title", ""))[:45] for v in bottom_videos)
        lines.append(f"- Angles plus faibles à éviter/renouveler : {avoid_titles}")

    prompt_block = "\n".join(lines)[:800]
    summary_parts = [f"{len(viewed_videos)} vidéos analysées"]
    if preferred_categories:
        summary_parts.append(f"top niches={', '.join(preferred_categories)}")
    if short_views and long_views:
        summary_parts.append("leader=short" if (sum(short_views) / len(short_views)) >= (sum(long_views) / len(long_views)) else "leader=long")

    return {
        "has_data": True,
        "prompt_block": prompt_block,
        "preferred_categories": preferred_categories,
        "summary_line": " | ".join(summary_parts),
    }


def format_daily_digest(analytics_data: dict[str, Any]) -> tuple[str, str] | None:
    """Format a compact French evening digest for ntfy push notification."""
    if not isinstance(analytics_data, dict) or not analytics_data.get("stats_scope_ready"):
        return None
    account = analytics_data.get("account") or {}
    videos = [v for v in analytics_data.get("videos", []) if isinstance(v, dict)]
    if not account and not videos:
        return None

    followers = _safe_int(account.get("follower_count"))
    likes_total = _safe_int(account.get("likes_count"))
    video_count = _safe_int(account.get("video_count")) or len(videos)

    delta_str = ""
    snapshots = [s for s in analytics_data.get("snapshots", []) if isinstance(s, dict)]
    if len(snapshots) >= 2:
        prev_followers = _safe_int(snapshots[-2].get("followers"))
        diff = followers - prev_followers
        if diff > 0:
            delta_str = f" (+{diff})"
        elif diff < 0:
            delta_str = f" ({diff})"

    lines = [
        f"Abonnés : {followers}{delta_str}",
        f"Likes totaux : {likes_total} | Vidéos : {video_count}",
    ]

    if videos:
        top = max(videos, key=lambda v: float(v.get("score", 0.0)))
        lines.append(
            f"\nTop vidéo : {str(top.get('title', ''))[:70]}\n"
            f"{_safe_int(top.get('view_count'))} vues · {_safe_int(top.get('like_count'))} likes · "
            f"{_safe_int(top.get('comment_count'))} com · {_safe_int(top.get('share_count'))} partages"
        )

        # Optimization focus line
        cat_scores: dict[str, list[float]] = {}
        for v in videos:
            cat = str(v.get("category", "")).strip()
            if cat and _safe_int(v.get("view_count")) > 0:
                cat_scores.setdefault(cat, []).append(float(v.get("score", 0.0)))
        short_views = [_safe_int(v.get("view_count")) for v in videos if v.get("bucket") == "short" and _safe_int(v.get("view_count")) > 0]
        long_views = [_safe_int(v.get("view_count")) for v in videos if v.get("bucket") == "long" and _safe_int(v.get("view_count")) > 0]

        focus_bits: list[str] = []
        if cat_scores:
            best_cat = max(cat_scores.items(), key=lambda kv: sum(kv[1]) / len(kv[1]))[0]
            focus_bits.append(f"niche {best_cat}")
        if short_views and long_views:
            leader = "format court" if (sum(short_views) / len(short_views)) >= (sum(long_views) / len(long_views)) else "format long"
            focus_bits.append(leader)
        if focus_bits:
            lines.append(f"\nFocus auto-optimisation : {', '.join(focus_bits)}")

        top_views = max((_safe_int(v.get("view_count")) for v in videos), default=0)
        lab_mode = str(analytics_data.get("lab_mode", "explore") or "explore")
        if lab_mode == "lock_in":
            leaderboard = analytics_data.get("format_leaderboard") or {}
            winner_name = ""
            best_v = -1
            for row in leaderboard.values():
                if isinstance(row, dict) and _safe_int(row.get("max_views")) > best_v:
                    best_v = _safe_int(row.get("max_views"))
                    winner_name = str(row.get("name", ""))
            lines.append(f"Mode Lab : LOCK-IN sur {winner_name or 'format gagnant'} ({best_v} vues)")
        else:
            lines.append(f"Mode Lab : EXPLORATION (record {top_views} / cible 1000 vues)")

    title = f"Bilan Velox - {followers} abonnes{delta_str}"
    return (title, "\n".join(lines))


def detect_new_milestone_alert(analytics_data: dict[str, Any]) -> tuple[str, str, str] | None:
    """Return (milestone_key, title, body) once when a video crosses 500 or 1 000 views."""
    if not isinstance(analytics_data, dict):
        return None
    alerted = {str(x) for x in (analytics_data.get("alerted_milestones") or [])}
    videos = [v for v in analytics_data.get("videos", []) if isinstance(v, dict)]

    # Check 1 000-view breakout first, then 500-view promising signal (skip 500 if video already >= 1 000)
    for threshold, label in ((1000, "CAP 1 000 VUES ATTEINT — LOCK-IN ACTIVE !"), (500, "CAP 500 VUES DEPASSE !")):
        for v in videos:
            vid = str(v.get("id", "")).strip()
            views = _safe_int(v.get("view_count"))
            if not vid or views < threshold:
                continue
            if threshold == 500 and (views >= 1000 or f"{vid}:1000" in alerted):
                continue
            key = f"{vid}:{threshold}"
            if key in alerted:
                continue
            fid = str(v.get("format_id", "") or "format").strip()
            vtitle = str(v.get("title", "") or "Vidéo Velox")[:80]
            likes = _safe_int(v.get("like_count"))
            comments = _safe_int(v.get("comment_count"))
            shares = _safe_int(v.get("share_count"))
            action = (
                "Velox verrouille automatiquement ce format gagnant (80 % des prochaines vidéos) pour viser 10k+ vues !"
                if threshold >= 1000
                else "Format prometteur détecté : Velox va lui donner plus de tests pour confirmer vers les 1 000 vues !"
            )
            body = (
                f"{vtitle}\n"
                f"Format : {fid}\n"
                f"{views} vues · {likes} likes · {comments} com · {shares} partages\n\n{action}"
            )
            return (key, label, body)
    return None
