"""Topic selection, Wikipedia verification, YouTube Shorts discovery, and deduplication."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from src.config import GEMINI_API_KEY, GEMINI_MODEL, HISTORY_FILE, HTTP_HEADERS, YOUTUBE_API_KEY

logger = logging.getLogger(__name__)

FRENCH_STOPWORDS = {
    "alors",
    "apres",
    "avant",
    "avec",
    "cette",
    "comme",
    "contre",
    "dans",
    "deux",
    "elle",
    "entre",
    "etait",
    "faire",
    "histoire",
    "lhistoire",
    "mais",
    "meme",
    "mystere",
    "nous",
    "plus",
    "pour",
    "quand",
    "sans",
    "secret",
    "sont",
    "sous",
    "tous",
    "tout",
    "tres",
    "une",
    "vers",
    "vous",
}


@dataclass
class Topic:
    """Verified historical topic ready for scriptwriting."""

    slug: str
    title: str
    angle: str
    wikipedia_title: str
    wikipedia_url: str
    wikipedia_summary: str
    wikipedia_image_url: str = ""
    source: str = "gemini_wikipedia"


def _strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def slugify(text: str) -> str:
    """Convert any French title into a stable URL/filename-safe slug."""
    cleaned = _strip_accents(text).lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")
    return cleaned[:80] or "sujet-historique"


def _normalize_tokens(text: str) -> set[str]:
    plain = _strip_accents(text).lower()
    tokens = re.findall(r"[a-z0-9]{3,}", plain)
    return {tok for tok in tokens if tok not in FRENCH_STOPWORDS}


def load_history(history_path: Path = HISTORY_FILE) -> list[dict[str, Any]]:
    """Load processed topic history from JSON file."""
    if not history_path.exists():
        return []
    try:
        raw = json.loads(history_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return raw
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Impossible de lire %s (%s). Utilisation d'un historique vide.", history_path, exc)
    return []


def save_history(history: list[dict[str, Any]], history_path: Path = HISTORY_FILE) -> None:
    """Persist processed topic history to JSON file."""
    history_path.parent.mkdir(parents=True, exist_ok=True)
    history_path.write_text(
        json.dumps(history, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def record_topic(
    topic: Topic,
    history: list[dict[str, Any]] | None = None,
    history_path: Path = HISTORY_FILE,
) -> list[dict[str, Any]]:
    """Append a completed topic to history.json and return the updated list."""
    entries = load_history(history_path) if history is None else history
    if is_duplicate(topic.title, topic.slug, entries):
        return entries
    entries.append(
        {
            "slug": topic.slug,
            "title": topic.title,
            "wikipedia_title": topic.wikipedia_title,
            "wikipedia_url": topic.wikipedia_url,
            "source": topic.source,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    save_history(entries, history_path)
    return entries


def is_duplicate(title: str, slug: str, history: list[dict[str, Any]]) -> bool:
    """Return True if a candidate matches an already-processed topic."""
    candidate_slug = slugify(slug or title)
    candidate_norm = _strip_accents(title).lower().strip()
    candidate_tokens = _normalize_tokens(title)

    for entry in history:
        if not isinstance(entry, dict):
            continue
        existing_slug = slugify(str(entry.get("slug", "") or entry.get("title", "")))
        existing_title = str(entry.get("title", ""))
        existing_wiki = str(entry.get("wikipedia_title", ""))
        existing_norm = _strip_accents(existing_title).lower().strip()

        if candidate_slug and existing_slug and candidate_slug == existing_slug:
            return True
        if candidate_norm and existing_norm and candidate_norm == existing_norm:
            return True
        if existing_wiki and _strip_accents(existing_wiki).lower().strip() == candidate_norm:
            return True

        existing_tokens = _normalize_tokens(f"{existing_title} {existing_wiki}")
        if candidate_tokens and existing_tokens:
            overlap = len(candidate_tokens & existing_tokens)
            ratio = overlap / min(len(candidate_tokens), len(existing_tokens))
            if overlap >= 2 and ratio >= 0.7:
                return True
    return False


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _create_gemini_client():
    from google import genai

    if not GEMINI_API_KEY:
        raise ValueError("La variable d'environnement GEMINI_API_KEY est manquante.")
    return genai.Client(api_key=GEMINI_API_KEY)


def fetch_wikipedia_summary(query: str) -> dict[str, str] | None:
    """Verify a historical topic against fr.wikipedia.org and return summary metadata."""
    cleaned_query = query.strip()
    if not cleaned_query:
        return None

    try:
        search_resp = requests.get(
            "https://fr.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": cleaned_query,
                "srlimit": 3,
                "format": "json",
            },
            headers=HTTP_HEADERS,
            timeout=20,
        )
        search_resp.raise_for_status()
        results = search_resp.json().get("query", {}).get("search", [])
    except Exception as exc:
        logger.warning("Échec de la recherche Wikipedia pour '%s': %s", cleaned_query, exc)
        return None

    for item in results:
        page_title = str(item.get("title", "")).strip()
        if not page_title:
            continue
        encoded_title = quote(page_title.replace(" ", "_"), safe="")
        try:
            summary_resp = requests.get(
                f"https://fr.wikipedia.org/api/rest_v1/page/summary/{encoded_title}",
                headers=HTTP_HEADERS,
                timeout=20,
            )
            if summary_resp.status_code != 200:
                continue
            data = summary_resp.json()
        except Exception as exc:
            logger.debug("Erreur summary Wikipedia pour '%s': %s", page_title, exc)
            continue

        if data.get("type") == "disambiguation":
            continue
        extract = str(data.get("extract", "")).strip()
        if len(extract) < 120:
            continue

        canonical_url = (
            data.get("content_urls", {}).get("desktop", {}).get("page", "")
            or f"https://fr.wikipedia.org/wiki/{encoded_title}"
        )
        image_url = (
            data.get("originalimage", {}).get("source", "")
            or data.get("thumbnail", {}).get("source", "")
        )
        return {
            "title": str(data.get("title", page_title)).strip(),
            "url": str(canonical_url).strip(),
            "summary": extract,
            "image_url": str(image_url).strip(),
        }

    return None


def fetch_on_this_day_events(max_events: int = 12) -> list[str]:
    """Fetch 'On this day' historical events from French Wikipedia for daily variety."""
    now = datetime.now(timezone.utc)
    url = f"https://fr.wikipedia.org/api/rest_v1/feed/onthisday/events/{now.month:02d}/{now.day:02d}"
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=20)
        resp.raise_for_status()
        events = resp.json().get("events", [])
    except Exception as exc:
        logger.debug("Impossible de récupérer 'On this day': %s", exc)
        return []

    formatted: list[str] = []
    for ev in events[:max_events]:
        year = ev.get("year")
        text = str(ev.get("text", "")).strip()
        if year and text:
            formatted.append(f"{year} : {text}")
    return formatted


def _fetch_youtube_history_shorts(max_per_query: int = 6) -> list[dict[str, str]]:
    """Scan recent viral US history Shorts via YouTube Data API v3."""
    if not YOUTUBE_API_KEY:
        return []

    published_after = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    queries = [
        "hidden history facts #shorts",
        "forgotten historical mysteries #shorts",
        "untold history #shorts",
    ]
    seen_ids: set[str] = set()
    shorts: list[dict[str, str]] = []

    for query in queries:
        try:
            resp = requests.get(
                "https://www.googleapis.com/youtube/v3/search",
                params={
                    "key": YOUTUBE_API_KEY,
                    "part": "snippet",
                    "q": query,
                    "type": "video",
                    "videoDuration": "short",
                    "order": "viewCount",
                    "relevanceLanguage": "en",
                    "publishedAfter": published_after,
                    "maxResults": max_per_query,
                },
                timeout=20,
            )
            resp.raise_for_status()
            items = resp.json().get("items", [])
        except Exception as exc:
            logger.warning("Erreur YouTube API pour '%s': %s", query, exc)
            continue

        for item in items:
            vid = item.get("id", {}).get("videoId", "")
            snippet = item.get("snippet", {})
            if not vid or vid in seen_ids:
                continue
            seen_ids.add(vid)
            shorts.append(
                {
                    "title": str(snippet.get("title", "")).strip(),
                    "description": str(snippet.get("description", "")).strip()[:220],
                    "channel": str(snippet.get("channelTitle", "")).strip(),
                }
            )

    logger.info("YouTube Shorts scannés : %d résultats uniques.", len(shorts))
    return shorts


def _ask_gemini_for_candidates(
    history: list[dict[str, Any]],
    youtube_shorts: list[dict[str, str]] | None = None,
    on_this_day: list[str] | None = None,
    extra_excluded: list[str] | None = None,
) -> list[dict[str, str]]:
    """Ask Gemini (gemini-3.5-flash-lite) for 8 unusual, verified historical mystery candidates."""
    from google.genai import types

    client = _create_gemini_client()
    excluded_titles = [str(item.get("title", "")) for item in history if item.get("title")]
    if extra_excluded:
        excluded_titles.extend(extra_excluded)
    excluded_block = "\n".join(f"- {t}" for t in excluded_titles[-80:]) or "- (aucun)"

    context_parts: list[str] = []
    if youtube_shorts:
        yt_lines = "\n".join(
            f"- {s['title']} | {s['description']}" for s in youtube_shorts[:15]
        )
        context_parts.append(
            "Inspirations de Shorts US récents (niche Histoire — identifie les vrais faits historiques derrière ces titres) :\n"
            + yt_lines
        )
    if on_this_day:
        otd_lines = "\n".join(f"- {line}" for line in on_this_day[:10])
        context_parts.append(
            "Événements du jour sur Wikipedia (source d'inspiration facultative) :\n" + otd_lines
        )
    context_block = "\n\n".join(context_parts)

    prompt = f"""Tu es un chercheur historique et scénariste viral TikTok français spécialisé dans la niche « Histoire cachée & mystères vérifiés ».

Propose exactement 8 sujets historiques RÉELS, vérifiés, insolites, troublants ou méconnus du grand public français.
Évite les clichés ultra-connus (Titanic, Pyramides, Jules César, Napoléon à Waterloo, Pompéi, Jack l'Éventreur, Atlantide).
Privilégie des histoires captivantes avec un vrai rebondissement, un mystère documenté, une opération secrète déclassifiée, une disparition réelle ou une découverte archéologique/scientifique vérifiable sur fr.wikipedia.org.

Sujets DÉJÀ TRAITÉS (interdiction absolue de les répéter ou d'en proposer une variante proche) :
{excluded_block}

{context_block}

Réponds UNIQUEMENT en JSON valide respectant exactement cette structure :
{{
  "candidates": [
    {{
      "title": "Titre accrocheur en français (5 à 10 mots)",
      "wikipedia_query": "Titre exact probable de l'article sur fr.wikipedia.org",
      "angle": "En 1 à 2 phrases, l'angle dramatique et mystérieux pour TikTok"
    }}
  ]
}}"""

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.9,
        ),
    )
    payload = json.loads(_strip_json_fences(response.text or "{}"))
    candidates = payload.get("candidates", [])
    if not isinstance(candidates, list):
        return []
    return [c for c in candidates if isinstance(c, dict)]


def _build_topics_from_candidates(
    candidates: list[dict[str, str]],
    history: list[dict[str, Any]],
    selected: list[Topic],
    source_label: str,
    target_count: int,
) -> list[str]:
    """Verify candidate list on Wikipedia and deduplicate against history & current batch."""
    seen_titles: list[str] = []
    temp_history = list(history) + [
        {"slug": t.slug, "title": t.title, "wikipedia_title": t.wikipedia_title}
        for t in selected
    ]

    for cand in candidates:
        if len(selected) >= target_count:
            break
        title = str(cand.get("title", "")).strip()
        wiki_query = str(cand.get("wikipedia_query", "") or title).strip()
        angle = str(cand.get("angle", "")).strip()
        if not title or not wiki_query:
            continue

        seen_titles.append(title)
        slug = slugify(title)
        if is_duplicate(title, slug, temp_history):
            logger.info("Sujet ignoré (doublon historique) : %s", title)
            continue

        wiki_data = fetch_wikipedia_summary(wiki_query)
        if not wiki_data and wiki_query != title:
            wiki_data = fetch_wikipedia_summary(title)
        if not wiki_data:
            logger.info("Sujet ignoré (non vérifié sur fr.wikipedia.org) : %s", wiki_query)
            continue

        wiki_title = wiki_data["title"]
        if is_duplicate(wiki_title, slugify(wiki_title), temp_history):
            logger.info("Sujet ignoré (doublon Wikipedia) : %s", wiki_title)
            continue

        topic = Topic(
            slug=slug,
            title=title,
            angle=angle or f"L'histoire méconnue et vérifiée derrière {wiki_title}.",
            wikipedia_title=wiki_title,
            wikipedia_url=wiki_data["url"],
            wikipedia_summary=wiki_data["summary"],
            wikipedia_image_url=wiki_data.get("image_url", ""),
            source=source_label,
        )
        selected.append(topic)
        temp_history.append(
            {"slug": topic.slug, "title": topic.title, "wikipedia_title": topic.wikipedia_title}
        )
        logger.info("Sujet validé [%s] : %s (%s)", source_label, topic.title, topic.wikipedia_url)

    return seen_titles


def select_topics(count: int = 2, history_path: Path = HISTORY_FILE) -> list[Topic]:
    """Select `count` unique, Wikipedia-verified historical topics."""
    history = load_history(history_path)
    selected: list[Topic] = []
    extra_excluded: list[str] = []

    # Step 1: Optional YouTube Shorts US scan if YOUTUBE_API_KEY is configured
    if YOUTUBE_API_KEY:
        logger.info("YOUTUBE_API_KEY détecté : analyse des Shorts US récents (niche Histoire)...")
        shorts = _fetch_youtube_history_shorts()
        if shorts:
            try:
                yt_candidates = _ask_gemini_for_candidates(
                    history=history,
                    youtube_shorts=shorts,
                    extra_excluded=extra_excluded,
                )
                extra_excluded.extend(
                    _build_topics_from_candidates(
                        yt_candidates, history, selected, "youtube_shorts_wikipedia", count
                    )
                )
            except Exception as exc:
                logger.warning("Échec de la sélection via YouTube Shorts (%s). Bascule vers Gemini + Wikipedia.", exc)
    else:
        logger.info("YOUTUBE_API_KEY absent : mode gemini-3.5-flash-lite + Wikipedia FR.")

    # Step 2: Gemini + Wikipedia FR mode (up to 2 rounds)
    on_this_day = fetch_on_this_day_events()
    for attempt in range(1, 3):
        if len(selected) >= count:
            break
        logger.info("Recherche Gemini + Wikipedia (round %d/2, %d/%d sujets validés)...", attempt, len(selected), count)
        candidates = _ask_gemini_for_candidates(
            history=history,
            on_this_day=on_this_day if attempt == 1 else None,
            extra_excluded=extra_excluded,
        )
        extra_excluded.extend(
            _build_topics_from_candidates(
                candidates, history, selected, "gemini_wikipedia", count
            )
        )

    if len(selected) < count:
        raise RuntimeError(
            f"Seulement {len(selected)}/{count} sujets uniques vérifiés sur Wikipedia ont été trouvés."
        )
    return selected[:count]
