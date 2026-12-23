"""French TikTok script generation powered by Gemini 2.5 Flash."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from src.config import GEMINI_API_KEY, GEMINI_MODEL
from src.topic_selector import Topic

logger = logging.getLogger(__name__)


@dataclass
class Scene:
    """Single visual scene and its corresponding French narration."""

    index: int
    narration: str
    visual_prompt: str
    wikimedia_query: str


@dataclass
class VideoScript:
    """Complete structured script ready for TTS, image generation, and publishing."""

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


def _clean_narration(text: str) -> str:
    """Remove stage directions, emojis, markdown markers, and extra whitespace."""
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
    for default_tag in ("#histoire", "#mystere", "#histoirecachee", "#culturegenerale", "#pourtoi"):
        if len(result) >= 6:
            break
        if default_tag not in seen:
            seen.add(default_tag)
            result.append(default_tag)
    return result[:10]


def _ensure_prompt_style(prompt: str) -> str:
    base = prompt.strip().rstrip(".")
    lower = base.lower()
    additions: list[str] = []
    if "9:16" not in lower and "vertical" not in lower:
        additions.append("vertical 9:16 composition")
    if "cinematic" not in lower:
        additions.append("dark cinematic chiaroscuro lighting")
    if "no text" not in lower:
        additions.append("no text, no letters, no watermark")
    if additions:
        return f"{base}, {', '.join(additions)}"
    return base


def _parse_script_payload(payload: dict, topic: Topic) -> VideoScript:
    raw_scenes = payload.get("scenes", [])
    if not isinstance(raw_scenes, list) or len(raw_scenes) < 10:
        raise ValueError(f"Nombre de scènes insuffisant dans la réponse Gemini ({len(raw_scenes)}).")

    scenes: list[Scene] = []
    for idx, item in enumerate(raw_scenes[:16], start=1):
        if not isinstance(item, dict):
            continue
        narration = _clean_narration(str(item.get("narration", "")))
        visual_prompt = _ensure_prompt_style(str(item.get("visual_prompt", "")))
        wiki_query = str(item.get("wikimedia_query", "") or topic.wikipedia_title).strip()
        if not narration:
            continue
        scenes.append(
            Scene(
                index=idx,
                narration=narration,
                visual_prompt=visual_prompt
                or f"Dark moody historical scene illustrating {topic.wikipedia_title}, vertical 9:16 composition, cinematic lighting, no text, no letters, no watermark",
                wikimedia_query=wiki_query,
            )
        )

    if len(scenes) < 12:
        logger.warning("Le script contient %d scènes (cible 12 à 16).", len(scenes))

    full_narration = " ".join(scene.narration for scene in scenes)
    cover_title = str(payload.get("cover_title", topic.title)).strip()
    cover_subtitle = str(payload.get("cover_subtitle", "UN FAIT HISTORIQUE VÉRIFIÉ")).strip()
    tiktok_description = str(
        payload.get("tiktok_description", f"{topic.title}. Qu'en penses-tu ?")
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
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=temperature,
        ),
    )
    return json.loads(_strip_json_fences(response.text or "{}"))


def _build_base_prompt(topic: Topic, target_words: str = "190 à 220", expand_note: str = "") -> str:
    return f"""Tu es un scénariste d'élite pour TikTok (niche « Histoire cachée & mystères vérifiés »).
Écris un script en français naturel, captivant et rythmé, fidèle aux faits historiques ci-dessous (ne rien inventer).

SUJET : {topic.title}
ANGLE : {topic.angle}
SOURCE WIKIPEDIA VÉRIFIÉE ({topic.wikipedia_title}) :
{topic.wikipedia_summary}

{expand_note}

EXIGENCES STRICTES :
1. Durée parlée cible : 68 à 82 secondes → total STRICT de **{target_words} mots** répartis sur les scènes.
2. Accroche choc dans les 3 premières secondes (Scène 1) : commence directement par le fait le plus troublant. INTERDICTION de dire « Bonjour », « Saviez-vous que » ou « Dans cette vidéo ».
3. Découpage en **12 à 16 scènes** précises (idéalement 14 scènes).
4. Pour chaque scène :
   - `narration` : texte EXACT lu par la voix off en français. Zéro didascalie, zéro crochet `[...]`, zéro emoji, phrases fluides et percutantes.
   - `visual_prompt` : prompt descriptif en ANGLAIS pour génération d'image IA Flux, format vertical 9:16, esthétique cinématographique sombre (dark chiaroscuro, dramatic atmospheric lighting, photorealistic historical details), terminer par `no text, no letters, no watermark`.
   - `wikimedia_query` : 2 à 4 mots-clés historiques factuels (ex: lieu, personnage, époque) pour recherche photo fallback sur Wikimedia Commons.
5. Conclusion mémorable dans la dernière scène avec une phrase qui pousse à réfléchir ou commenter.
6. Métadonnées TikTok :
   - `cover_title` : 3 à 6 mots chocs en français (ex: `LE SECRET DE 1912`).
   - `cover_subtitle` : 4 à 8 mots en français qui créent de la curiosité.
   - `tiktok_description` : 2 à 3 phrases accrocheuses en français + une question pour les commentaires.
   - `hashtags` : liste de 6 à 10 hashtags pertinents en français commençant par `#`.

Réponds UNIQUEMENT en JSON valide respectant cette structure exacte :
{{
  "cover_title": "...",
  "cover_subtitle": "...",
  "scenes": [
    {{
      "narration": "...",
      "visual_prompt": "...",
      "wikimedia_query": "..."
    }}
  ],
  "tiktok_description": "...",
  "hashtags": ["#histoire", "#mystere"]
}}"""


def generate_script(topic: Topic) -> VideoScript:
    """Generate a 12-16 scene French TikTok script grounded in Wikipedia."""
    logger.info("Rédaction du script Gemini pour : %s", topic.title)
    payload = _call_gemini_script(_build_base_prompt(topic))
    script = _parse_script_payload(payload, topic)
    word_count = _count_words(script.full_narration)
    logger.info("Script initial généré : %d scènes, %d mots.", len(script.scenes), word_count)

    if word_count < 175 or len(script.scenes) < 12:
        logger.info("Script un peu court (%d mots, %d scènes). Demande d'expansion...", word_count, len(script.scenes))
        expand_note = (
            f"ATTENTION : La tentative précédente faisait seulement {word_count} mots et {len(script.scenes)} scènes. "
            "Cette fois, développe davantage les détails historiques vérifiés, le suspense et les conséquences "
            "pour atteindre OBLIGATOIREMENT 195 à 225 mots et 13 à 16 scènes."
        )
        retry_payload = _call_gemini_script(_build_base_prompt(topic, target_words="195 à 225", expand_note=expand_note), temperature=0.75)
        retry_script = _parse_script_payload(retry_payload, topic)
        retry_words = _count_words(retry_script.full_narration)
        logger.info("Script enrichi : %d scènes, %d mots.", len(retry_script.scenes), retry_words)
        if retry_words > word_count or len(retry_script.scenes) >= 12:
            script = retry_script

    return script


def expand_script_for_duration(script: VideoScript, current_duration: float) -> VideoScript:
    """Expand an existing script when synthesized audio falls below minimum TikTok length."""
    logger.info("Expansion supplémentaire du script (durée actuelle %.1fs < 62s)...", current_duration)
    expand_note = (
        f"IMPORTANT : La voix off générée à partir du script précédent ne durait que {current_duration:.1f} secondes. "
        "Allonge le récit avec des détails historiques vérifiés issus du résumé Wikipedia pour atteindre "
        "STRICTEMENT 220 à 245 mots sur 14 à 16 scènes, afin de dépasser 70 secondes à l'oral."
    )
    payload = _call_gemini_script(_build_base_prompt(script.topic, target_words="220 à 245", expand_note=expand_note), temperature=0.7)
    expanded = _parse_script_payload(payload, script.topic)
    logger.info("Script étendu : %d scènes, %d mots.", len(expanded.scenes), _count_words(expanded.full_narration))
    return expanded
