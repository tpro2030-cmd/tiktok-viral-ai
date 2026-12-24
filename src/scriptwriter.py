"""Emotional 61-65s monetizable French TikTok script generation for Velox (gemini-3.5-flash-lite)."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from src.config import CHANNEL_NAME, GEMINI_API_KEY, GEMINI_MODEL
from src.http_retry import is_retryable_api_error, retry_with_backoff
from src.topic_selector import Topic

logger = logging.getLogger(__name__)

PHOTOREALISTIC_STYLE = (
    "ultra-realistic cinematic photography, shot on 35mm lens, "
    "dramatic lighting, moody shadows, hyper-detailed, 8k, "
    "vertical 9:16 composition, no text, no watermark"
)
_FORBIDDEN_STYLE_RE = re.compile(
    r"\b(?:cartoon|anime|illustration|illustrated|oil painting|painting|drawing|sketch|watercolor|3d render|comic)\b",
    flags=re.IGNORECASE,
)


@dataclass
class Scene:
    """Single visual scene and its corresponding French narration."""

    index: int
    narration: str
    visual_prompt: str
    wikimedia_query: str
    stock_video_query: str = ""


@dataclass
class VideoScript:
    """Complete structured script ready for Edge-TTS, visuals, subtitles, and TikTok publishing."""

    topic: Topic
    cover_title: str
    cover_subtitle: str
    scenes: list[Scene]
    full_narration: str
    tiktok_description: str
    hashtags: list[str]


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


def _clean_narration(text: str) -> str:
    """Remove stage directions and markdown markers while keeping expressive punctuation."""
    cleaned = re.sub(r"\[[^\]]*\]", "", text)
    cleaned = re.sub(r"\([^)]*(?:musique|sfx|bruit|voix|pause|zoom)[^)]*\)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[*_`#]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _count_words(text: str) -> int:
    return len(re.findall(r"[\w'’-]+", text))


def _normalize_hashtags(tags: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        tag = str(raw).strip().replace(" ", "")
        if not tag:
            continue
        if not tag.startswith("#"):
            tag = f"#{tag}"
        key = tag.lower()
        if key not in seen:
            seen.add(key)
            result.append(tag)
    for default_tag in ("#velox", "#insolite", "#viral", "#tech", "#mystere", "#pourtoi"):
        if len(result) >= 6:
            break
        if default_tag not in seen:
            seen.add(default_tag)
            result.append(default_tag)
    return result[:10]


def _ensure_prompt_style(prompt: str) -> str:
    cleaned = _FORBIDDEN_STYLE_RE.sub("", prompt)
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.")
    if not cleaned:
        return PHOTOREALISTIC_STYLE

    lower = cleaned.lower()
    additions: list[str] = []
    if "ultra-realistic cinematic photography" not in lower:
        additions.append(PHOTOREALISTIC_STYLE)
    else:
        for req in ("shot on 35mm lens", "dramatic lighting", "moody shadows", "hyper-detailed", "8k", "9:16", "no text", "no watermark"):
            if req not in lower:
                additions.append(req)
    if additions:
        return f"{cleaned}, {', '.join(additions)}"
    return cleaned


def _parse_script_payload(payload: dict, topic: Topic) -> VideoScript:
    raw_scenes = payload.get("scenes", [])
    if not isinstance(raw_scenes, list) or len(raw_scenes) < 5:
        count = len(raw_scenes) if isinstance(raw_scenes, list) else 0
        raise ValueError(f"Nombre de scènes insuffisant dans la réponse Gemini ({count}).")

    scenes: list[Scene] = []
    for idx, item in enumerate(raw_scenes[:16], start=1):
        if not isinstance(item, dict):
            continue
        narration = _clean_narration(str(item.get("narration", "")))
        raw_prompt = str(item.get("visual_prompt", "")).strip()
        visual_prompt = (
            _ensure_prompt_style(raw_prompt)
            if raw_prompt
            else f"Dramatic real-world scene illustrating {topic.title}, {PHOTOREALISTIC_STYLE}"
        )
        wiki_query = str(item.get("wikimedia_query", "") or topic.title).strip()
        stock_query = str(item.get("stock_video_query", "") or wiki_query).strip()
        if not narration:
            continue
        scenes.append(
            Scene(
                index=idx,
                narration=narration,
                visual_prompt=visual_prompt,
                wikimedia_query=wiki_query,
                stock_video_query=stock_query,
            )
        )

    if len(scenes) < 5:
        raise ValueError(f"Nombre de scènes valides insuffisant après filtrage ({len(scenes)}).")
    if len(scenes) < 14:
        logger.warning("Le script contient %d scènes (cible 14 à 16).", len(scenes))

    full_narration = " ".join(scene.narration for scene in scenes)
    cover_title = str(payload.get("cover_title", topic.title)).strip()
    cover_subtitle = str(payload.get("cover_subtitle", "C'EST COMPLETEMENT FOU")).strip()
    tiktok_description = str(
        payload.get("tiktok_description", f"{topic.title}. Tu en penses quoi ?")
    ).strip()
    hashtags = _normalize_hashtags(payload.get("hashtags", []) if isinstance(payload.get("hashtags"), list) else [])

    return VideoScript(
        topic=topic,
        cover_title=cover_title,
        cover_subtitle=cover_subtitle,
        scenes=scenes,
        full_narration=full_narration,
        tiktok_description=tiktok_description,
        hashtags=hashtags,
    )


def _call_gemini_script(prompt: str, temperature: float = 0.8) -> dict:
    from google import genai
    from google.genai import types

    if not GEMINI_API_KEY:
        raise ValueError("La variable d'environnement GEMINI_API_KEY est manquante.")

    client = genai.Client(api_key=GEMINI_API_KEY)

    def _call() -> dict:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=temperature,
            ),
        )
        return _parse_json_lenient(response.text or "{}")

    return retry_with_backoff(
        _call,
        max_attempts=4,
        base_delay=2.0,
        should_retry=lambda e: isinstance(e, (json.JSONDecodeError, ValueError)) or is_retryable_api_error(e),
        label=f"Gemini Script ({GEMINI_MODEL})",
    )


def _build_base_prompt(topic: Topic, target_words: str = "165 à 180", expand_note: str = "") -> str:
    return f"""Tu es le scénariste viral de la chaîne TikTok faceless « {CHANNEL_NAME} ».
Raconte ce fait viral en français naturel, percutant et émotionnel, comme si tu confiais une info hallucinante à un ami.
Reste 100 % fidèle aux faits ci-dessous (ne rien inventer).

CATÉGORIE : {topic.category}
SUJET : {topic.title}
ANGLE : {topic.angle}
FAITS SOURCE :
{topic.context_facts}

{expand_note}

RÈGLES DE NARRATION & RÉTENTION VIRALE (PRIORITÉ ABSOLUE) :
- **ZÉRO ton encyclopédique, scolaire ou robotique.** Parle de façon orale, vive, directe et naturelle.
- **0–2 s : Hook stop-scroll (Scène 1)** : balance immédiatement le détail le plus fou ou une curiosité irrésistible ! INTERDICTION de dire « Bonjour », « Saviez-vous que » ou « Dans cette vidéo ».
- **Milieu de vidéo (~30–35 s, Scènes 7–8) : pic de rétention / rebondissement** : relance l'attention avec un twist ou une escalade + micro-promesse anti-swipe (ex. « Reste bien jusqu'à la fin, le dernier détail change tout... » ou « C'est pour ce genre de dossier que les gens suivent {CHANNEL_NAME}... »).
- Rythme rapide, phrases courtes, questions rhétoriques, pauses expressives avec `...`, ponctuation vivante (`!`, `?`).
- **Dernière scène : double déclencheur engagement + abonnement série** : termine par une question courte qui donne envie de commenter/enregistrer + un appel à l'action orienté série pour suivre **{CHANNEL_NAME}** (ex. « Tu connaissais ce secret ? Dis-le en commentaire et abonne-toi à {CHANNEL_NAME} pour ne pas rater le prochain dossier ! »).

EXIGENCES TECHNIQUES STRICTES :
1. Durée parlée cible (débit +5%) : **61 à 65 secondes** (format monétisable TikTok > 1 minute) → total STRICT de **{target_words} mots**.
2. Découpage en **14 à 16 scènes** dynamiques (environ 4 secondes par visuel).
3. Pour chaque scène :
   - `narration` : texte EXACT lu par la voix off en français (10 à 13 mots par scène). Zéro didascalie, zéro crochet `[...]`, zéro emoji.
   - `visual_prompt` : prompt en ANGLAIS ultra-détaillé, synchronisé avec la phrase, incluant exactement : `{PHOTOREALISTIC_STYLE}`. INTERDICTION du style dessin, cartoon, anime ou peinture.
   - `wikimedia_query` : 2 à 4 mots-clés factuels en anglais/français pour image fallback.
   - `stock_video_query` : 2 à 3 mots-clés visuels simples en ANGLAIS pour recherche vidéo verticale HD (ex: `deep ocean dark`, `microchip lab`, `rocket launch night`).
4. Métadonnées TikTok optimisées :
   - `cover_title` : **2 à 4 mots chocs ultra-courts (max 24 caractères)** en français, conçus pour ressortir immédiatement en miniature sur la grille TikTok (ex: `LE SECRET DU REGARD`, `PIÈGE MENTAL CACHÉ`, `ARRÊTÉ PAR UN OISEAU`).
   - `cover_subtitle` : 4 à 7 mots intriguants en français.
   - `tiktok_description` : 1 à 2 phrases virales + question qui déclenche les commentaires.
   - `hashtags` : 6 à 9 hashtags français pertinents commençant par `#` (inclure `#velox`).

Réponds UNIQUEMENT en JSON valide respectant cette structure exacte :
{{
  "cover_title": "...",
  "cover_subtitle": "...",
  "scenes": [
    {{
      "narration": "...",
      "visual_prompt": "...",
      "wikimedia_query": "...",
      "stock_video_query": "..."
    }}
  ],
  "tiktok_description": "...",
  "hashtags": ["#velox", "#insolite", "#viral"]
}}"""


def _request_parsed_script(prompt: str, topic: Topic, temperature: float = 0.8) -> VideoScript:
    """Call Gemini and parse the returned script payload, retrying on invalid JSON or broken scenes."""

    def _call_and_parse() -> VideoScript:
        payload = _call_gemini_script(prompt, temperature=temperature)
        return _parse_script_payload(payload, topic)

    return retry_with_backoff(
        _call_and_parse,
        max_attempts=3,
        base_delay=1.5,
        should_retry=lambda e: isinstance(e, (json.JSONDecodeError, ValueError)),
        label="Gemini Script Parse",
    )


def generate_script(topic: Topic) -> VideoScript:
    """Generate a punchy 61-65s monetizable emotional French TikTok script for Velox."""
    logger.info("Rédaction du script Velox (%s) : %s", GEMINI_MODEL, topic.title)
    script = _request_parsed_script(_build_base_prompt(topic), topic)
    word_count = _count_words(script.full_narration)
    logger.info("Script initial généré : %d scènes, %d mots.", len(script.scenes), word_count)

    if word_count < 158 or word_count > 188 or len(script.scenes) < 14:
        logger.info("Ajustement durée/scènes du script (%d mots, %d scènes)...", word_count, len(script.scenes))
        expand_note = (
            f"AJUSTEMENT REQUIS : la tentative précédente faisait {word_count} mots et {len(script.scenes)} scènes. "
            'Tu DOIS obligatoirement renvoyer STRICTEMENT 14 à 16 objets dans le tableau "scenes" et un total de 165 à 180 mots pour tenir entre 61 et 65 secondes.'
        )
        retry_script = _request_parsed_script(
            _build_base_prompt(topic, target_words="165 à 180", expand_note=expand_note),
            topic,
            temperature=0.75,
        )
        retry_words = _count_words(retry_script.full_narration)
        logger.info("Script ajusté : %d scènes, %d mots.", len(retry_script.scenes), retry_words)
        orig_ok = len(script.scenes) >= 14
        retry_ok = len(retry_script.scenes) >= 14
        if (
            (retry_ok and not orig_ok)
            or (retry_ok == orig_ok and abs(retry_words - 172) < abs(word_count - 172))
            or (not orig_ok and not retry_ok and len(retry_script.scenes) > len(script.scenes))
        ):
            script = retry_script

    return script


def expand_script_for_duration(script: VideoScript, current_duration: float) -> VideoScript:
    """Expand script if synthesized voice-over falls below the 60.5s monetization floor."""
    logger.info("Expansion script Velox (durée actuelle %.1fs < 60.5s)...", current_duration)
    expand_note = (
        f"IMPORTANT : la voix off ne durait que {current_duration:.1f} secondes (en dessous du minimum monétisable de 1 minute). "
        "Ajoute un peu de suspense et de détails factuels (ton oral/vivant) pour atteindre STRICTEMENT "
        "175 à 188 mots sur 14 à 16 scènes (objectif final : 62 à 64 secondes, strictement > 60 s)."
    )
    expanded = _request_parsed_script(
        _build_base_prompt(script.topic, target_words="175 à 188", expand_note=expand_note),
        script.topic,
        temperature=0.75,
    )
    logger.info("Script étendu : %d scènes, %d mots.", len(expanded.scenes), _count_words(expanded.full_narration))
    return expanded


def trim_script_for_duration(script: VideoScript, current_duration: float) -> VideoScript:
    """Tighten script slightly if synthesized voice-over exceeds 65.5s."""
    logger.info("Raccourcissement léger script Velox (durée actuelle %.1fs > 65.5s)...", current_duration)
    trim_note = (
        f"IMPORTANT : la voix off durait {current_duration:.1f} secondes (un peu trop longue). "
        "Resserre légèrement les phrases tout en gardant le hook choc, le rebondissement de milieu de vidéo et l'appel à l'action Velox, "
        "pour atteindre STRICTEMENT 160 à 172 mots sur 14 à 16 scènes (objectif final : 61 à 64 secondes)."
    )
    trimmed = _request_parsed_script(
        _build_base_prompt(script.topic, target_words="160 à 172", expand_note=trim_note),
        script.topic,
        temperature=0.7,
    )
    logger.info("Script resserré : %d scènes, %d mots.", len(trimmed.scenes), _count_words(trimmed.full_narration))
    return trimmed
