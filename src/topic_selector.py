"""Global viral topic sourcing (YouTube Data API v3 + Gemini 3.5 Flash-lite) with deduplication."""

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

from src.config import (
    CHANNEL_NAME,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    HISTORY_FILE,
    HTTP_HEADERS,
    YOUTUBE_API_KEY,
)
from src.http_retry import is_retryable_api_error, request_with_retry, retry_with_backoff

logger = logging.getLogger(__name__)

VIRAL_SEARCH_QUERIES: tuple[tuple[str, str], ...] = (
    ("Rupture & Amour", "heartbreak breakup moving on emotional truth #shorts"),
    ("Solitude & Silence", "feeling lonely nobody checks on you life truth #shorts"),
    ("Histoires de vie", "emotional short life story moral lesson #shorts"),
    ("Déception & Respect", "being too nice people take advantage respect yourself #shorts"),
    ("Force mentale", "overcoming hard times pain resilience advice #shorts"),
    ("Amour & Sacrifice", "silent sacrifices loyalty love reality #shorts"),
    ("Guérison & Bonheur", "healing after heartbreak finding peace happiness #shorts"),
    ("Relations & Vérité", "letting go someone you love emotional #shorts"),
)


def _select_rotated_queries(
    count: int = 3,
    preferred_categories: list[str] | None = None,
) -> list[tuple[str, str]]:
    """Deterministically rotate queries per run slot, prioritizing winning categories if provided."""
    now = datetime.now(timezone.utc)
    slot = now.timetuple().tm_yday * 12 + (now.hour // 2)
    total = len(VIRAL_SEARCH_QUERIES)
    start = (slot * count) % total
    rotated = [VIRAL_SEARCH_QUERIES[(start + i) % total] for i in range(total)]

    chosen: list[tuple[str, str]] = []
    if preferred_categories:
        top_pref = _strip_accents(preferred_categories[0]).lower().strip()
        if top_pref:
            # Find matching query (rotated order keeps variety across runs)
            for item in rotated:
                cat_norm = _strip_accents(item[0]).lower().strip()
                if cat_norm == top_pref or top_pref in cat_norm or cat_norm in top_pref:
                    chosen.append(item)
                    break

    for item in rotated:
        if len(chosen) >= min(count, total):
            break
        if item not in chosen:
            chosen.append(item)
    return chosen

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
    "incroyable",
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
    """Validated viral topic ready for Velox scriptwriting."""

    slug: str
    title: str
    category: str
    angle: str
    context_facts: str
    source_url: str
    youtube_video_id: str = ""
    fallback_image_url: str = ""
    source: str = "youtube_viral"


def _strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def slugify(text: str) -> str:
    """Convert any French title into a stable filename-safe slug."""
    cleaned = _strip_accents(text).lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")
    return cleaned[:70] or "sujet-viral"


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
        logger.warning("Impossible de lire %s (%s). Historique vide utilisé.", history_path, exc)
    return []


def save_history(history: list[dict[str, Any]], history_path: Path = HISTORY_FILE) -> None:
    """Persist processed topic history to JSON file."""
    history_path.parent.mkdir(parents=True, exist_ok=True)
    history_path.write_text(
        json.dumps(history, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


TOPIC_GENERIC_WORDS: set[str] = {
    "psychologie",
    "psychologique",
    "technique",
    "regle",
    "piege",
    "tactique",
    "comment",
    "astuce",
    "secret",
    "mental",
    "mentale",
    "detruire",
    "dominer",
    "utiliser",
    "instantanement",
    "secondes",
    "nimporte",
    "monde",
    "personne",
    "vraie",
    "faire",
    "pouvoir",
}


def _core_concept_tokens(text: str) -> set[str]:
    """Return distinctive topic concept tokens with generic Psychology framing words removed."""
    return _normalize_tokens(text) - TOPIC_GENERIC_WORDS


def is_duplicate(
    title: str,
    slug: str,
    history: list[dict[str, Any]],
    youtube_video_id: str = "",
) -> bool:
    """Return True if a candidate matches or semantically duplicates an already-processed topic."""
    candidate_slug = slugify(slug or title)
    candidate_norm = _strip_accents(title).lower().strip()
    candidate_tokens = _normalize_tokens(title)
    cand_core = _core_concept_tokens(title)
    vid = youtube_video_id.strip()
    total_hist = len(history)

    for idx, entry in enumerate(history):
        if not isinstance(entry, dict):
            continue
        if vid and str(entry.get("youtube_video_id", "")).strip() == vid:
            return True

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
            if overlap >= 2 and ratio >= 0.6:
                return True

        # Core-concept anti-redundancy against the last 25 videos (catches near-variants in same niche)
        if idx >= max(0, total_hist - 25) and cand_core:
            exist_core = _core_concept_tokens(existing_title)
            if exist_core:
                core_overlap = len(cand_core & exist_core)
                min_core = min(len(cand_core), len(exist_core))
                core_ratio = core_overlap / min_core
                if (core_overlap >= 2 and core_ratio >= 0.5) or (
                    core_overlap >= 1 and min_core <= 2 and core_ratio >= 0.5
                ):
                    return True
    return False


def record_topic(
    topic: Topic,
    history: list[dict[str, Any]] | None = None,
    history_path: Path = HISTORY_FILE,
    format_id: str = "",
) -> list[dict[str, Any]]:
    """Append a completed topic to history.json (including angle for anti-redundancy) and return updated list."""
    entries = load_history(history_path) if history is None else history
    if is_duplicate(topic.title, topic.slug, entries, youtube_video_id=topic.youtube_video_id):
        return entries

    entry: dict[str, Any] = {
        "slug": topic.slug,
        "title": topic.title,
        "category": topic.category,
        "angle": (topic.angle or "").strip()[:180],
        "source_url": topic.source_url,
        "source": topic.source,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if topic.youtube_video_id:
        entry["youtube_video_id"] = topic.youtube_video_id
    if format_id:
        entry["format_id"] = format_id.strip().lower()

    entries.append(entry)
    save_history(entries, history_path)
    return entries


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _parse_json_lenient(raw_text: str) -> dict:
    """Parse Gemini JSON output tolerating markdown fences, preamble, and trailing commas."""
    text = _strip_json_fences(raw_text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
        text = re.sub(r",\s*([}\]])", r"\1", text)
        parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Réponse JSON Gemini inattendue (objet JSON attendu).")
    return parsed


def _create_gemini_client():
    from google import genai

    if not GEMINI_API_KEY:
        raise ValueError("La variable d'environnement GEMINI_API_KEY est manquante.")
    return genai.Client(api_key=GEMINI_API_KEY)


def fetch_wikipedia_summary(query: str) -> dict[str, str] | None:
    """Optionally enrich a topic with verified French Wikipedia context."""
    cleaned_query = query.strip()
    if not cleaned_query:
        return None

    try:
        search_resp = request_with_retry(
            "GET",
            "https://fr.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": cleaned_query,
                "srlimit": 2,
                "format": "json",
            },
            headers=HTTP_HEADERS,
            timeout=20,
            max_attempts=3,
            label="Wikipedia Search",
        )
        search_resp.raise_for_status()
        results = search_resp.json().get("query", {}).get("search", [])
    except Exception as exc:
        logger.debug("Recherche Wikipedia échouée pour '%s': %s", cleaned_query, exc)
        return None

    for item in results:
        page_title = str(item.get("title", "")).strip()
        if not page_title:
            continue
        encoded_title = quote(page_title.replace(" ", "_"), safe="")
        try:
            summary_resp = request_with_retry(
                "GET",
                f"https://fr.wikipedia.org/api/rest_v1/page/summary/{encoded_title}",
                headers=HTTP_HEADERS,
                timeout=20,
                max_attempts=2,
                label="Wikipedia Summary",
            )
            if summary_resp.status_code != 200:
                continue
            data = summary_resp.json()
        except Exception:
            continue

        if data.get("type") == "disambiguation":
            continue
        extract = str(data.get("extract", "")).strip()
        if len(extract) < 100:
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


def _fetch_youtube_viral_candidates(
    max_per_query: int = 5,
    days_back: int = 14,
    preferred_categories: list[str] | None = None,
    custom_queries: list[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Fetch and rank recent global viral Shorts across Velox pillars using YouTube Data API v3."""
    if not YOUTUBE_API_KEY:
        return []

    published_after = (datetime.now(timezone.utc) - timedelta(days=days_back)).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw_by_id: dict[str, dict[str, Any]] = {}

    selected_queries = (
        list(custom_queries)
        if custom_queries
        else _select_rotated_queries(3, preferred_categories=preferred_categories)
    )
    logger.info(
        "Créneau 2h — catégories YouTube sélectionnées : %s",
        ", ".join(cat for cat, _q in selected_queries),
    )

    for category, query in selected_queries:
        try:
            resp = request_with_retry(
                "GET",
                "https://www.googleapis.com/youtube/v3/search",
                params={
                    "key": YOUTUBE_API_KEY,
                    "part": "snippet",
                    "q": query,
                    "type": "video",
                    "videoDuration": "short",
                    "order": "viewCount",
                    "publishedAfter": published_after,
                    "maxResults": max_per_query,
                },
                timeout=20,
                max_attempts=3,
                label=f"YouTube Search ({category})",
            )
            if resp.status_code != 200:
                logger.warning("YouTube Search (%s) HTTP %d : %s", category, resp.status_code, resp.text[:220])
                continue
            items = resp.json().get("items", [])
        except Exception as exc:
            logger.warning("Erreur YouTube Search (%s) : %s", category, exc)
            continue

        for item in items:
            vid = str(item.get("id", {}).get("videoId", "")).strip()
            snippet = item.get("snippet", {})
            if not vid or vid in raw_by_id:
                continue
            raw_by_id[vid] = {
                "video_id": vid,
                "category": category,
                "title": str(snippet.get("title", "")).strip(),
                "description": str(snippet.get("description", "")).strip()[:260],
                "channel": str(snippet.get("channelTitle", "")).strip(),
                "published_at": str(snippet.get("publishedAt", "")).strip(),
                "views": 0,
                "url": f"https://www.youtube.com/watch?v={vid}",
            }

    if not raw_by_id:
        return []

    # Enrich with real view counts in a single batched videos.list request
    ids = list(raw_by_id.keys())[:50]
    try:
        stats_resp = request_with_retry(
            "GET",
            "https://www.googleapis.com/youtube/v3/videos",
            params={
                "key": YOUTUBE_API_KEY,
                "part": "statistics",
                "id": ",".join(ids),
            },
            timeout=20,
            max_attempts=3,
            label="YouTube Videos Stats",
        )
        if stats_resp.status_code == 200:
            for item in stats_resp.json().get("items", []):
                vid = str(item.get("id", "")).strip()
                if vid in raw_by_id:
                    views_str = item.get("statistics", {}).get("viewCount", "0")
                    try:
                        raw_by_id[vid]["views"] = int(views_str)
                    except (TypeError, ValueError):
                        raw_by_id[vid]["views"] = 0
    except Exception as exc:
        logger.debug("Enrichissement statistiques YouTube ignoré : %s", exc)

    ranked = sorted(raw_by_id.values(), key=lambda v: v["views"], reverse=True)
    logger.info("YouTube viral sourcing : %d vidéos récentes analysées (top=%s vues).", len(ranked), f"{ranked[0]['views']:,}")
    return ranked


def _ask_gemini_for_topics(
    history: list[dict[str, Any]],
    youtube_trends: list[dict[str, Any]] | None = None,
    extra_excluded: list[str] | None = None,
    optimization_block: str = "",
    format_spec: Any = None,
) -> list[dict[str, str]]:
    """Select the strongest viral, high-retention topics in French via Gemini with retry."""
    from google.genai import types

    client = _create_gemini_client()
    valid_hist = [item for item in history if isinstance(item, dict) and item.get("title")]
    recent_slice = valid_hist[-30:]
    older_slice = valid_hist[-80:-30] if len(valid_hist) > 30 else []
    excluded_lines: list[str] = [f"- {str(item.get('title', '')).strip()}" for item in older_slice]
    for item in recent_slice:
        t_str = str(item.get("title", "")).strip()
        ang = str(item.get("angle", "") or "").strip()
        excluded_lines.append(f"- {t_str}" + (f" (angle déjà traité : {ang})" if ang else ""))
    if extra_excluded:
        excluded_lines.extend(f"- {t}" for t in extra_excluded if str(t).strip())
    excluded_block = "\n".join(excluded_lines[-80:]) or "- (aucun)"

    subtheme_block = ""
    if format_spec is not None and (
        getattr(format_spec, "id", "") == "dark_psychology_fast"
        or str(getattr(format_spec, "category", "")).lower() == "psychologie"
    ):
        from src.format_lab import pick_psychology_subtheme

        st_name, st_examples = pick_psychology_subtheme(history)
        subtheme_block = (
            f"\nSOUS-THÈME PRIORITAIRE DU JOUR : **{st_name}**\n"
            f"Exemples d'angles neufs à explorer : {st_examples}\n"
            f"CONSIGNE ANTI-REDONDANCE : reste dans la niche Psychologie, mais choisis un mécanisme 100 % NOUVEAU — "
            f"interdit de répéter un conseil déjà dit. Si tu complètes un grand sujet apprécié, aborde-le sous un angle complémentaire inédit.\n"
        )

    recent_cats = [
        str(item.get("category", "")).strip()
        for item in history[-2:]
        if isinstance(item, dict) and item.get("category")
    ]
    anti_repeat_note = (
        f"ANTI-RÉPÉTITION : évite de reprendre exactement le même sous-thème que les 2 dernières vidéos ({', '.join(recent_cats)})."
        if recent_cats
        else ""
    )

    if youtube_trends:
        trend_lines = "\n".join(
            f"- [ID={v['video_id']}] ({v['category']}, {v['views']:,} vues) {v['title']} — {v['description']}"
            for v in youtube_trends[:20]
        )
        source_block = (
            "INSPIRATIONS VIRALES DÉTECTÉES SUR YOUTUBE (derniers 14 jours) :\n"
            + trend_lines
            + "\n\nSélectionne ou adapte les 6 idées les plus virales et captivantes (remplis `youtube_video_id` avec l'ID exact si tu t'en inspires directement, sinon laisse vide)."
        )
    else:
        source_block = (
            "Aucune tendance YouTube disponible : propose 6 concepts 100 % originaux et ultra-viraux pour ce format. "
            "Laisse `youtube_video_id` vide."
        )

    opt_section = f"\n{optimization_block.strip()}\n" if optimization_block.strip() else ""

    if format_spec is not None:
        prompt = f"""Tu es le directeur créatif du **Velox Viral Lab** (chaîne TikTok « {CHANNEL_NAME} »).
FORMAT TESTÉ AUJOURD'HUI : **{format_spec.name}** (catégorie : `{format_spec.category}`).

CONSIGNE SPÉCIFIQUE DE CE FORMAT :
{format_spec.topic_prompt_rules}
{subtheme_block}
RÈGLES GÉNÉRALES :
- Zéro sujet mou, scolaire ou déjà vu. Chaque concept doit accrocher dès la 1re seconde et pousser à **commenter, enregistrer ou demander une suite**.
{anti_repeat_note}

{source_block}
{opt_section}
SUJETS DÉJÀ TRAITÉS (INTERDICTION ABSOLUE de les répéter ou d'en proposer une variante proche) :
{excluded_block}

Réponds UNIQUEMENT en JSON valide respectant exactement cette structure :
{{
  "candidates": [
    {{
      "title": "Titre viral accrocheur en français (5 à 10 mots)",
      "category": "{format_spec.category}",
      "angle": "L'accroche choc / promesse en 1 à 2 phrases pour captiver dès la 1re seconde",
      "facts_summary": "3 à 5 phrases décrivant le concept, les faits/rebondissements clés et la chute ou le cliffhanger",
      "search_query": "2 à 4 mots-clés visuels en anglais",
      "youtube_video_id": "ID exact de la vidéo YouTube source ou chaîne vide"
    }}
  ]
}}"""
    else:
        prompt = f"""Tu es le directeur éditorial de la chaîne TikTok « {CHANNEL_NAME} ».
NOUVELLE LIGNE ÉDITORIALE (fort engagement, enregistrements, commentaires sincères & abonnements) :
Des **micro-histoires humaines** et des **vérités de vie profondément touchantes** dans lesquelles tout le monde peut se reconnaître :
**Rupture & Amour, Solitude & Silence, Histoires de vie, Déception & Respect, Force mentale, Amour & Sacrifice, Guérison & Bonheur, Relations & Vérité.**

RÈGLES ÉDITORIALES STRICTES :
- **Au moins 3 des 6 propositions** doivent être de vraies **micro-histoires vivantes** portées par un personnage réaliste du quotidien (ex. Lucas, Camille, Yanis, Inès, Thomas, Lina, Mehdi, Sarah...).
- **ZÉRO citation cliché ou creuse** (interdit : « N'abandonne jamais », « Crois en tes rêves », « Sois fort »). Parle de situations vraies, concrètes, qui serrent le cœur ou donnent envie de réagir.
- **ZÉRO sujet hors-ligne** (interdit : maths, astuces d'école, histoire ancienne, espace, ou « manipulation psychologique noire » abstraite).
{anti_repeat_note}

{source_block}
{opt_section}
SUJETS DÉJÀ TRAITÉS (INTERDICTION ABSOLUE de les répéter ou d'en proposer une variante proche) :
{excluded_block}

Réponds UNIQUEMENT en JSON valide respectant exactement cette structure :
{{
  "candidates": [
    {{
      "title": "Titre intime et accrocheur en français (5 à 10 mots)",
      "category": "Rupture & Amour | Solitude & Silence | Histoires de vie | Déception & Respect | Force mentale | Amour & Sacrifice | Guérison & Bonheur | Relations & Vérité",
      "angle": "L'émotion brute et la prise de conscience en 1 à 2 phrases pour captiver dès la 1re seconde",
      "facts_summary": "3 à 5 phrases décrivant la situation humaine réaliste, le tournant émotionnel et la leçon de vie (sans cliché)",
      "search_query": "2 à 4 mots-clés d'ambiance (ex: loneliness city night, heartbreak rain)",
      "youtube_video_id": "ID exact de la vidéo YouTube source ou chaîne vide"
    }}
  ]
}}"""

    def _call() -> dict:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.85,
            ),
        )
        return _parse_json_lenient(response.text or "{}")

    payload = retry_with_backoff(
        _call,
        max_attempts=4,
        base_delay=2.0,
        should_retry=lambda e: isinstance(e, (json.JSONDecodeError, ValueError)) or is_retryable_api_error(e),
        label=f"Gemini Topics ({GEMINI_MODEL})",
    )
    candidates = payload.get("candidates", [])
    if not isinstance(candidates, list):
        return []
    return [c for c in candidates if isinstance(c, dict)]


def _build_topics_from_candidates(
    candidates: list[dict[str, str]],
    history: list[dict[str, Any]],
    selected: list[Topic],
    youtube_lookup: dict[str, dict[str, Any]],
    source_label: str,
    target_count: int,
) -> list[str]:
    seen_titles: list[str] = []
    temp_history = list(history) + [
        {"slug": t.slug, "title": t.title, "youtube_video_id": t.youtube_video_id}
        for t in selected
    ]

    for cand in candidates:
        if len(selected) >= target_count:
            break
        title = str(cand.get("title", "")).strip()
        category = str(cand.get("category", "Faits insolites")).strip() or "Faits insolites"
        angle = str(cand.get("angle", "")).strip()
        facts = str(cand.get("facts_summary", "")).strip()
        search_query = str(cand.get("search_query", "") or title).strip()
        yt_id = str(cand.get("youtube_video_id", "")).strip()
        if not title:
            continue

        seen_titles.append(title)
        slug = slugify(title)
        if is_duplicate(title, slug, temp_history, youtube_video_id=yt_id):
            logger.info("Sujet ignoré (déjà traité) : %s", title)
            continue

        source_url = ""
        fallback_image_url = ""
        if yt_id and yt_id in youtube_lookup:
            source_url = youtube_lookup[yt_id]["url"]

        # Optional French Wikipedia enrichment for extra verified detail & fallback image
        wiki_data = fetch_wikipedia_summary(search_query)
        if wiki_data:
            if not source_url:
                source_url = wiki_data["url"]
            fallback_image_url = wiki_data.get("image_url", "")
            if len(facts) < 180:
                facts = f"{facts} {wiki_data['summary']}".strip()
        elif not source_url:
            source_url = f"https://www.youtube.com/results?search_query={quote(title)}"

        if len(facts) < 60:
            logger.info("Sujet ignoré (contexte factuel insuffisant) : %s", title)
            continue

        topic = Topic(
            slug=slug,
            title=title,
            category=category,
            angle=angle or f"Un fait viral fascinant sur {title}.",
            context_facts=facts,
            source_url=source_url,
            youtube_video_id=yt_id if yt_id in youtube_lookup else "",
            fallback_image_url=fallback_image_url,
            source=source_label,
        )
        selected.append(topic)
        temp_history.append(
            {"slug": topic.slug, "title": topic.title, "youtube_video_id": topic.youtube_video_id}
        )
        logger.info("Sujet Velox validé [%s | %s] : %s", source_label, topic.category, topic.title)

    return seen_titles


def select_topics(
    count: int = 1,
    history_path: Path = HISTORY_FILE,
    optimization_brief: dict[str, Any] | None = None,
    format_spec: Any = None,
) -> list[Topic]:
    """Select `count` unique, high-retention viral topics for Velox."""
    history = load_history(history_path)
    selected: list[Topic] = []
    extra_excluded: list[str] = []
    preferred_categories = (
        list(optimization_brief.get("preferred_categories") or []) if optimization_brief else []
    )
    opt_block = str(optimization_brief.get("prompt_block", "") or "") if optimization_brief else ""
    custom_queries = None
    if format_spec is not None and getattr(format_spec, "youtube_queries", None):
        all_q = list(format_spec.youtube_queries)
        if len(all_q) > 3:
            start = (len(history) * 3) % len(all_q)
            rotated = [all_q[(start + i) % len(all_q)] for i in range(3)]
            custom_queries = [(format_spec.category, q) for q in rotated]
        else:
            custom_queries = [(format_spec.category, q) for q in all_q]

    # 1. Primary sourcing: global viral Shorts via YouTube Data API v3
    yt_trends: list[dict[str, Any]] = []
    if YOUTUBE_API_KEY:
        logger.info("Sourcing viral mondial YouTube Data API v3 activé...")
        yt_trends = _fetch_youtube_viral_candidates(
            preferred_categories=preferred_categories,
            custom_queries=custom_queries,
        )
        yt_lookup = {v["video_id"]: v for v in yt_trends}
        fresh_yt = [
            v for v in yt_trends
            if not is_duplicate(v["title"], slugify(v["title"]), history, youtube_video_id=v["video_id"])
        ]
        if fresh_yt:
            try:
                candidates = _ask_gemini_for_topics(
                    history=history,
                    youtube_trends=fresh_yt,
                    extra_excluded=extra_excluded,
                    optimization_block=opt_block,
                    format_spec=format_spec,
                )
                extra_excluded.extend(
                    _build_topics_from_candidates(
                        candidates, history, selected, yt_lookup, "youtube_viral", count
                    )
                )
            except Exception as exc:
                logger.warning("Échec de la sélection sur tendances YouTube (%s). Bascule vers Gemini fallback.", exc)
    else:
        logger.info("YOUTUBE_API_KEY absent : sourcing viral via %s + enrichissement Wikipedia.", GEMINI_MODEL)

    # 2. Fallback sourcing via Gemini (+ Wikipedia enrichment)
    for attempt in range(1, 3):
        if len(selected) >= count:
            break
        logger.info("Sélection fallback Gemini (%d/%d, %d/%d sujets validés)...", attempt, 2, len(selected), count)
        candidates = _ask_gemini_for_topics(
            history=history,
            youtube_trends=None,
            extra_excluded=extra_excluded,
            optimization_block=opt_block,
            format_spec=format_spec,
        )
        extra_excluded.extend(
            _build_topics_from_candidates(
                candidates, history, selected, {}, "gemini_viral", count
            )
        )

    if len(selected) < count:
        raise RuntimeError(f"Seulement {len(selected)}/{count} sujets viraux uniques ont été sélectionnés.")

    return selected[:count]
