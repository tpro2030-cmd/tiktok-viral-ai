"""Emotional 61-65s monetizable French TikTok script generation for Velox (gemini-3.5-flash-lite)."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from src.config import CHANNEL_NAME, DURATION_PROFILES, GEMINI_API_KEY, GEMINI_MODEL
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
    story_question: str = ""
    story_option_a: str = ""
    story_option_b: str = ""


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


def _parse_script_payload(
    payload: dict,
    topic: Topic,
    *,
    max_scenes: int = 16,
    min_target_scenes: int = 14,
) -> VideoScript:
    raw_scenes = payload.get("scenes", [])
    if not isinstance(raw_scenes, list) or len(raw_scenes) < 5:
        count = len(raw_scenes) if isinstance(raw_scenes, list) else 0
        raise ValueError(f"Nombre de scènes insuffisant dans la réponse Gemini ({count}).")

    scenes: list[Scene] = []
    for idx, item in enumerate(raw_scenes[:max_scenes], start=1):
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
    if len(scenes) < min_target_scenes:
        logger.warning("Le script contient %d scènes (cible %d à %d).", len(scenes), min_target_scenes, max_scenes)

    full_narration = " ".join(scene.narration for scene in scenes)
    cover_title = str(payload.get("cover_title", topic.title)).strip()
    cover_subtitle = str(payload.get("cover_subtitle", "C'EST COMPLETEMENT FOU")).strip()
    tiktok_description = str(
        payload.get("tiktok_description", f"{topic.title}. Tu en penses quoi ?")
    ).strip()
    hashtags = _normalize_hashtags(payload.get("hashtags", []) if isinstance(payload.get("hashtags"), list) else [])
    if hashtags and tiktok_description:
        tag_set = {t.lower() for t in hashtags}
        desc_tokens = tiktok_description.split()
        while desc_tokens and desc_tokens[-1].startswith("#") and desc_tokens[-1].lower() in tag_set:
            desc_tokens.pop()
        tiktok_description = " ".join(desc_tokens).strip() or tiktok_description

    raw_quiz = payload.get("story_quiz") if isinstance(payload.get("story_quiz"), dict) else {}
    story_question = _clean_narration(str(raw_quiz.get("question", "") or "")).strip()[:75]
    story_option_a = _clean_narration(str(raw_quiz.get("option_a", "") or "")).strip()[:28]
    story_option_b = _clean_narration(str(raw_quiz.get("option_b", "") or "")).strip()[:28]
    if not story_question:
        story_question = f"Tu connaissais ce secret : {cover_title} ?"[:75]
    if not story_option_a:
        story_option_a = "OUI, JE SAVAIS"
    if not story_option_b:
        story_option_b = "NON, CHOQUE"

    return VideoScript(
        topic=topic,
        cover_title=cover_title,
        cover_subtitle=cover_subtitle,
        scenes=scenes,
        full_narration=full_narration,
        tiktok_description=tiktok_description,
        hashtags=hashtags,
        story_question=story_question,
        story_option_a=story_option_a,
        story_option_b=story_option_b,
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


def _build_base_prompt(
    topic: Topic,
    target_words: str | None = None,
    expand_note: str = "",
    video_format: str = "long",
    optimization_block: str = "",
) -> str:
    profile = DURATION_PROFILES.get(video_format, DURATION_PROFILES["long"])
    words_label = target_words or f"{profile['min_words']} à {profile['max_words']}"
    dur_min = int(float(profile["target_min_duration_sec"]))
    dur_max = int(float(profile["target_max_duration_sec"]))
    min_sc = int(profile["min_scenes"])
    max_sc = int(profile["max_scenes"])
    format_tag = "format court ultra-nerveux" if video_format == "short" else "format monétisable TikTok > 1 minute"
    opt_section = f"\n{optimization_block.strip()}\n" if optimization_block.strip() else ""
    return f"""Tu es le scénariste viral de la chaîne TikTok faceless « {CHANNEL_NAME} ».
Raconte ce fait viral en français naturel, percutant et émotionnel, comme si tu confiais une info hallucinante à un ami.
Reste 100 % fidèle aux faits ci-dessous (ne rien inventer).

CATÉGORIE : {topic.category}
SUJET : {topic.title}
ANGLE : {topic.angle}
FAITS SOURCE :
{topic.context_facts}
{opt_section}
{expand_note}

RÈGLES DE NARRATION & RÉTENTION VIRALE (PRIORITÉ ABSOLUE) :
- **ZÉRO ton encyclopédique, scolaire ou robotique.** Parle de façon orale, vive, directe et naturelle.
- **0–2 s : Hook stop-scroll (Scène 1)** : balance immédiatement le détail le plus fou ou une curiosité irrésistible ! INTERDICTION de dire « Bonjour », « Saviez-vous que » ou « Dans cette vidéo ».
- **Milieu de vidéo ({profile['twist_window']}) : pic de rétention / rebondissement** : relance l'attention avec un twist ou une escalade + micro-promesse anti-swipe (ex. « Reste bien jusqu'à la fin, le dernier détail change tout... » ou « C'est pour ce genre de dossier que les gens suivent {CHANNEL_NAME}... »).
- Rythme rapide, phrases courtes, questions rhétoriques, pauses expressives avec `...`, ponctuation vivante (`!`, `?`).
- **Dernière scène : double déclencheur engagement + abonnement série** : termine par une question courte qui donne envie de commenter/enregistrer + un appel à l'action orienté série pour suivre **{CHANNEL_NAME}** (ex. « Tu connaissais ce secret ? Dis-le en commentaire et abonne-toi à {CHANNEL_NAME} pour ne pas rater le prochain dossier ! »).

EXIGENCES TECHNIQUES STRICTES :
1. Durée parlée cible (débit +5%) : **{dur_min} à {dur_max} secondes** ({format_tag}) → total STRICT de **{words_label} mots**.
2. Découpage en **{min_sc} à {max_sc} scènes** dynamiques ({profile['sec_per_scene']} secondes par visuel).
3. Pour chaque scène :
   - `narration` : texte EXACT lu par la voix off en français ({profile['words_per_scene']} mots par scène). Zéro didascalie, zéro crochet `[...]`, zéro emoji.
   - `visual_prompt` : prompt en ANGLAIS ultra-détaillé, synchronisé avec la phrase, incluant exactement : `{PHOTOREALISTIC_STYLE}`. INTERDICTION du style dessin, cartoon, anime ou peinture.
   - `wikimedia_query` : 2 à 4 mots-clés factuels en anglais/français pour image fallback.
   - `stock_video_query` : 2 à 3 mots-clés visuels simples en ANGLAIS pour recherche vidéo verticale HD (ex: `deep ocean dark`, `microchip lab`, `rocket launch night`).
4. Métadonnées TikTok optimisées :
   - `cover_title` : **2 à 4 mots chocs ultra-courts (max 24 caractères)** en français, conçus pour ressortir immédiatement en miniature sur la grille TikTok (ex: `LE SECRET DU REGARD`, `PIÈGE MENTAL CACHÉ`, `ARRÊTÉ PAR UN OISEAU`).
   - `cover_subtitle` : 4 à 7 mots intriguants en français.
   - `tiktok_description` : 1 à 2 phrases virales + question qui déclenche les commentaires (ne mets PAS de hashtags ici).
   - `hashtags` : 6 à 9 hashtags français pertinents commençant par `#` (inclure `#velox`).
5. Story interactive TikTok (`story_quiz`, zéro emoji) :
   - `question` : question courte, clivante ou intrigante liée à la vidéo (max 65 caractères, en français).
   - `option_a` : choix A court et percutant (max 22 caractères).
   - `option_b` : choix B court et percutant (max 22 caractères).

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
  "hashtags": ["#velox", "#insolite", "#viral"],
  "story_quiz": {{
    "question": "...",
    "option_a": "...",
    "option_b": "..."
  }}
}}"""


def _request_parsed_script(
    prompt: str,
    topic: Topic,
    temperature: float = 0.8,
    *,
    max_scenes: int = 16,
    min_target_scenes: int = 14,
) -> VideoScript:
    """Call Gemini and parse the returned script payload, retrying on invalid JSON or broken scenes."""

    def _call_and_parse() -> VideoScript:
        payload = _call_gemini_script(prompt, temperature=temperature)
        return _parse_script_payload(
            payload,
            topic,
            max_scenes=max_scenes,
            min_target_scenes=min_target_scenes,
        )

    return retry_with_backoff(
        _call_and_parse,
        max_attempts=3,
        base_delay=1.5,
        should_retry=lambda e: isinstance(e, (json.JSONDecodeError, ValueError)),
        label="Gemini Script Parse",
    )


def generate_script(
    topic: Topic,
    video_format: str = "long",
    optimization_block: str = "",
) -> VideoScript:
    """Generate a punchy emotional French TikTok script calibrated for 'short' (35-42s) or 'long' (61-65s)."""
    profile = DURATION_PROFILES.get(video_format, DURATION_PROFILES["long"])
    min_sc = int(profile["min_scenes"])
    max_sc = int(profile["max_scenes"])
    min_w = int(profile["min_words"])
    max_w = int(profile["max_words"])
    ideal_w = int(profile["ideal_words"])
    dur_min = int(float(profile["target_min_duration_sec"]))
    dur_max = int(float(profile["target_max_duration_sec"]))

    logger.info("Rédaction du script Velox (%s | %s) : %s", GEMINI_MODEL, profile["label"], topic.title)
    script = _request_parsed_script(
        _build_base_prompt(topic, video_format=video_format, optimization_block=optimization_block),
        topic,
        max_scenes=max_sc,
        min_target_scenes=min_sc,
    )
    word_count = _count_words(script.full_narration)
    logger.info("Script initial généré : %d scènes, %d mots.", len(script.scenes), word_count)

    if word_count < int(profile["word_floor"]) or word_count > int(profile["word_ceiling"]) or len(script.scenes) < min_sc:
        logger.info("Ajustement durée/scènes du script (%d mots, %d scènes)...", word_count, len(script.scenes))
        expand_note = (
            f"AJUSTEMENT REQUIS : la tentative précédente faisait {word_count} mots et {len(script.scenes)} scènes. "
            f'Tu DOIS obligatoirement renvoyer STRICTEMENT {min_sc} à {max_sc} objets dans le tableau "scenes" '
            f"et un total de {min_w} à {max_w} mots pour tenir entre {dur_min} et {dur_max} secondes."
        )
        retry_script = _request_parsed_script(
            _build_base_prompt(
                topic,
                target_words=f"{min_w} à {max_w}",
                expand_note=expand_note,
                video_format=video_format,
                optimization_block=optimization_block,
            ),
            topic,
            temperature=0.75,
            max_scenes=max_sc,
            min_target_scenes=min_sc,
        )
        retry_words = _count_words(retry_script.full_narration)
        logger.info("Script ajusté : %d scènes, %d mots.", len(retry_script.scenes), retry_words)
        orig_ok = len(script.scenes) >= min_sc
        retry_ok = len(retry_script.scenes) >= min_sc
        if (
            (retry_ok and not orig_ok)
            or (retry_ok == orig_ok and abs(retry_words - ideal_w) < abs(word_count - ideal_w))
            or (not orig_ok and not retry_ok and len(retry_script.scenes) > len(script.scenes))
        ):
            script = retry_script

    return script


def expand_script_for_duration(
    script: VideoScript,
    current_duration: float,
    video_format: str = "long",
    optimization_block: str = "",
) -> VideoScript:
    """Expand script if synthesized voice-over falls below the active profile floor."""
    profile = DURATION_PROFILES.get(video_format, DURATION_PROFILES["long"])
    min_sc = int(profile["min_scenes"])
    max_sc = int(profile["max_scenes"])
    low_w = int(profile["min_words"]) + 8
    high_w = int(profile["max_words"]) + 8
    dur_min = int(float(profile["target_min_duration_sec"]))
    dur_max = int(float(profile["target_max_duration_sec"]))

    logger.info(
        "Expansion script Velox (%s, durée actuelle %.1fs < %.1fs)...",
        video_format,
        current_duration,
        float(profile["expand_trigger_sec"]),
    )
    expand_note = (
        f"IMPORTANT : la voix off ne durait que {current_duration:.1f} secondes (en dessous du minimum cible de {dur_min} s). "
        f"Ajoute un peu de suspense et de détails factuels (ton oral/vivant) pour atteindre STRICTEMENT "
        f"{low_w} à {high_w} mots sur {min_sc} à {max_sc} scènes (objectif final : {dur_min + 1} à {dur_max - 1} secondes)."
    )
    expanded = _request_parsed_script(
        _build_base_prompt(
            script.topic,
            target_words=f"{low_w} à {high_w}",
            expand_note=expand_note,
            video_format=video_format,
            optimization_block=optimization_block,
        ),
        script.topic,
        temperature=0.75,
        max_scenes=max_sc,
        min_target_scenes=min_sc,
    )
    logger.info("Script étendu : %d scènes, %d mots.", len(expanded.scenes), _count_words(expanded.full_narration))
    return expanded


def trim_script_for_duration(
    script: VideoScript,
    current_duration: float,
    video_format: str = "long",
    optimization_block: str = "",
) -> VideoScript:
    """Tighten script slightly if synthesized voice-over exceeds the active profile ceiling."""
    profile = DURATION_PROFILES.get(video_format, DURATION_PROFILES["long"])
    min_sc = int(profile["min_scenes"])
    max_sc = int(profile["max_scenes"])
    low_w = max(75, int(profile["min_words"]) - 5)
    high_w = max(low_w + 10, int(profile["max_words"]) - 8)
    dur_min = int(float(profile["target_min_duration_sec"]))
    dur_max = int(float(profile["target_max_duration_sec"]))

    logger.info(
        "Raccourcissement léger script Velox (%s, durée actuelle %.1fs > %.1fs)...",
        video_format,
        current_duration,
        float(profile["trim_trigger_sec"]),
    )
    trim_note = (
        f"IMPORTANT : la voix off durait {current_duration:.1f} secondes (un peu trop longue). "
        f"Resserre légèrement les phrases tout en gardant le hook choc, le rebondissement de milieu de vidéo et l'appel à l'action Velox, "
        f"pour atteindre STRICTEMENT {low_w} à {high_w} mots sur {min_sc} à {max_sc} scènes (objectif final : {dur_min} à {dur_max - 1} secondes)."
    )
    trimmed = _request_parsed_script(
        _build_base_prompt(
            script.topic,
            target_words=f"{low_w} à {high_w}",
            expand_note=trim_note,
            video_format=video_format,
            optimization_block=optimization_block,
        ),
        script.topic,
        temperature=0.7,
        max_scenes=max_sc,
        min_target_scenes=min_sc,
    )
    logger.info("Script resserré : %d scènes, %d mots.", len(trimmed.scenes), _count_words(trimmed.full_narration))
    return trimmed
