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
    "ultra-realistic cinematic live-action film still, real human actor, shot on 35mm lens, "
    "shallow depth of field, warm moody cinematic lighting, natural film grain, "
    "hyper-detailed, 8k, vertical 9:16 composition, no text, no watermark"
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
    speaker: str = "narrator"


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
    character_bible: str = ""
    episode_recap: str = ""
    cliffhanger: str = ""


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


DEFAULT_EMOTIONAL_TAGS: tuple[str, ...] = (
    "#velox",
    "#histoiredevie",
    "#emotion",
    "#rupture",
    "#veritedevie",
    "#pourtoi",
)


def _normalize_hashtags(tags: list[str], default_tags: tuple[str, ...] = DEFAULT_EMOTIONAL_TAGS) -> list[str]:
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
    for default_tag in default_tags:
        if len(result) >= 6:
            break
        if default_tag.lower() not in seen:
            seen.add(default_tag.lower())
            result.append(default_tag)
    return result[:10]


def _ensure_prompt_style(
    prompt: str,
    *,
    style_suffix: str = PHOTOREALISTIC_STYLE,
    forbid_illustration: bool = True,
) -> str:
    cleaned = _FORBIDDEN_STYLE_RE.sub("", prompt) if forbid_illustration else prompt
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.")
    if not cleaned:
        return style_suffix

    lower = cleaned.lower()
    if not forbid_illustration:
        additions: list[str] = []
        if "no text" not in lower:
            additions.append("no text")
        if "no watermark" not in lower:
            additions.append("no watermark")
        if "9:16" not in lower:
            additions.append("vertical 9:16 composition")
        # Append full art-direction suffix if key phrase missing
        anchor = style_suffix.split(",")[0].strip().lower()
        if anchor and anchor not in lower:
            return f"{cleaned}, {style_suffix}"
        if additions:
            return f"{cleaned}, {', '.join(additions)}"
        return cleaned

    additions = []
    if "live-action film still" not in lower:
        additions.append(style_suffix)
    else:
        for req in ("real human actor", "shot on 35mm lens", "warm moody cinematic lighting", "hyper-detailed", "8k", "9:16", "no text", "no watermark"):
            if req not in lower:
                additions.append(req)
    if additions:
        return f"{cleaned}, {', '.join(additions)}"
    return cleaned


def _normalize_speaker(raw: str) -> str:
    val = (raw or "").strip().lower()
    if val in ("hero", "kael", "kaël", "protagonist", "main"):
        return "hero"
    if val in ("villain", "dario", "boss", "antagonist", "enemy"):
        return "villain"
    if val in ("ally", "lyra", "heroine", "female", "sidekick"):
        return "ally"
    return "narrator"


def _parse_script_payload(
    payload: dict,
    topic: Topic,
    *,
    max_scenes: int = 16,
    min_target_scenes: int = 14,
    format_spec: object = None,
) -> VideoScript:
    raw_scenes = payload.get("scenes", [])
    if not isinstance(raw_scenes, list) or len(raw_scenes) < 5:
        count = len(raw_scenes) if isinstance(raw_scenes, list) else 0
        raise ValueError(f"Nombre de scènes insuffisant dans la réponse Gemini ({count}).")

    style_suffix = str(getattr(format_spec, "visual_style_suffix", "") or PHOTOREALISTIC_STYLE)
    forbid_illus = bool(getattr(format_spec, "forbid_illustration", True)) if format_spec is not None else True
    default_tags = tuple(getattr(format_spec, "default_hashtags", DEFAULT_EMOTIONAL_TAGS)) if format_spec is not None else DEFAULT_EMOTIONAL_TAGS
    character_bible = str(payload.get("character_bible", "") or "").strip()

    scenes: list[Scene] = []
    for idx, item in enumerate(raw_scenes[:max_scenes], start=1):
        if not isinstance(item, dict):
            continue
        narration = _clean_narration(str(item.get("narration", "")))
        raw_prompt = str(item.get("visual_prompt", "")).strip()
        if raw_prompt:
            if character_bible and len(raw_prompt) < 40:
                raw_prompt = f"{character_bible}, {raw_prompt}"
            visual_prompt = _ensure_prompt_style(
                raw_prompt,
                style_suffix=style_suffix,
                forbid_illustration=forbid_illus,
            )
        elif character_bible:
            visual_prompt = _ensure_prompt_style(
                f"{character_bible}, cinematic scene illustrating {topic.title}",
                style_suffix=style_suffix,
                forbid_illustration=forbid_illus,
            )
        else:
            visual_prompt = f"Cinematic scene illustrating {topic.title}, {style_suffix}"
        wiki_query = str(item.get("wikimedia_query", "") or topic.title).strip()
        stock_query = str(item.get("stock_video_query", "") or wiki_query).strip()
        speaker = _normalize_speaker(str(item.get("speaker", "")))
        if not narration:
            continue
        scenes.append(
            Scene(
                index=idx,
                narration=narration,
                visual_prompt=visual_prompt,
                wikimedia_query=wiki_query,
                stock_video_query=stock_query,
                speaker=speaker,
            )
        )

    if len(scenes) < 5:
        raise ValueError(f"Nombre de scènes valides insuffisant après filtrage ({len(scenes)}).")
    if len(scenes) < min_target_scenes:
        logger.warning("Le script contient %d scènes (cible %d à %d).", len(scenes), min_target_scenes, max_scenes)

    full_narration = " ".join(scene.narration for scene in scenes)
    cover_title = str(payload.get("cover_title", topic.title)).strip()
    cover_subtitle = str(payload.get("cover_subtitle", "REGARDE JUSQU'A LA FIN")).strip()
    tiktok_description = str(
        payload.get("tiktok_description", f"{topic.title}. Tu en penses quoi ?")
    ).strip()
    hashtags = _normalize_hashtags(
        payload.get("hashtags", []) if isinstance(payload.get("hashtags"), list) else [],
        default_tags=default_tags,
    )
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
        story_question = "Tu te reconnais dans cette histoire ?"
    if not story_option_a:
        story_option_a = "OUI, TELLEMENT"
    if not story_option_b:
        story_option_b = "PAS DU TOUT"

    episode_recap = _clean_narration(str(payload.get("episode_recap", "") or "")).strip()[:220]
    cliffhanger = _clean_narration(str(payload.get("cliffhanger", "") or "")).strip()[:180]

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
        character_bible=character_bible,
        episode_recap=episode_recap,
        cliffhanger=cliffhanger,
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
    format_spec: object = None,
    series_context: str = "",
    visual_world: dict[str, str] | None = None,
    recent_topics_block: str = "",
) -> str:
    profile = DURATION_PROFILES.get(video_format, DURATION_PROFILES["long"])
    words_label = target_words or f"{profile['min_words']} à {profile['max_words']}"
    dur_min = int(float(profile["target_min_duration_sec"]))
    dur_max = int(float(profile["target_max_duration_sec"]))
    if format_spec is not None and video_format == "short":
        min_sc, max_sc = format_spec.short_scenes_range
    else:
        min_sc = int(profile["min_scenes"])
        max_sc = int(profile["max_scenes"])
    format_tag = "format court ultra-nerveux" if video_format == "short" else "format monétisable TikTok > 1 minute"
    opt_section = f"\n{optimization_block.strip()}\n" if optimization_block.strip() else ""
    series_section = f"\n{series_context.strip()}\n" if series_context.strip() else ""
    world_section = ""
    if isinstance(visual_world, dict) and visual_world.get("name"):
        world_section = (
            f"\nUNIVERS VISUEL UNIQUE DE CETTE VIDÉO (anti déjà-vu) :\n"
            f"- Décor & ambiance : **{visual_world['name']}** ({visual_world.get('lighting', '')})\n"
            f"- Exemples `stock_video_query` (2–3 mots anglais, adapte et VARIE à chaque scène) : "
            f"`{visual_world.get('stock_examples', '')}`\n"
            f"- À ÉVITER sur cette vidéo : `{visual_world.get('avoid', '')}`\n"
            f"- Chaque scène DOIT utiliser un `stock_video_query` DIFFÉRENT — ne réutilise jamais le même plan ni les clichés 'dark suit / chess' d'une vidéo à l'autre !\n"
        )
    anti_redundancy_section = f"\n{recent_topics_block.strip()}\n" if recent_topics_block.strip() else ""

    if format_spec is not None:
        is_multi = bool(getattr(format_spec, "multi_voice", False))
        style_suffix = str(format_spec.visual_style_suffix)
        style_ban = (
            "INTERDICTION du style dessin, cartoon, anime ou peinture."
            if format_spec.forbid_illustration
            else f"Respecte STRICTEMENT le style visuel du format (`{format_spec.name}`) : ne retombe PAS en photo réaliste classique."
        )
        tags_example = ", ".join(f'"{t}"' for t in format_spec.default_hashtags[:3])
        speaker_rule = (
            '   - `speaker` : OBLIGATOIRE, qui parle exactement sur ce plan : `"hero"`, `"villain"`, `"ally"`, ou `"narrator"`. Alterne au moins 2 personnages différents pour un vrai dialogue !\n'
            if is_multi
            else ""
        )
        speaker_json = '      "speaker": "hero",\n' if is_multi else ""
        episode_json = (
            '  "episode_recap": "Résumé en 1 phrase de ce qui s est passé dans cet épisode",\n'
            '  "cliffhanger": "La phrase finale de suspense pour l épisode suivant",\n'
            if is_multi
            else ""
        )
        return f"""Tu es le scénariste créatif du **Velox Viral Lab** (chaîne TikTok « {CHANNEL_NAME} »).
FORMAT ACTUEL : **{format_spec.name}** ({format_spec.category}).
Objectif : créer une vidéo **captivante, originale et ultra-partageable** dès la 1re seconde !

CATÉGORIE : {topic.category}
SUJET : {topic.title}
ACCROCHE / ANGLE : {topic.angle}
CONCEPT & DÉTAILS :
{topic.context_facts}
{series_section}{world_section}{anti_redundancy_section}{opt_section}
{expand_note}

RÈGLES DU FORMAT ({format_spec.name}) :
{format_spec.story_rules}
- Zéro ton robotique, scolaire ou « Bonjour ». Phrases courtes, rythme vivant, pauses naturelles avec `...`, ponctuation expressive (`!`, `?`).

EXIGENCES TECHNIQUES STRICTES :
1. Durée parlée cible (voix `{format_spec.tts_rate}`) : **{dur_min} à {dur_max} secondes** ({format_tag}) → total STRICT de **{words_label} mots**.
2. Découpage en **{min_sc} à {max_sc} scènes** dynamiques ({profile['sec_per_scene']} secondes par plan).
3. **`character_bible` (cohérence visuelle) :** {format_spec.character_guidance}
4. Pour chaque scène :
{speaker_rule}   - `narration` : texte EXACT lu par la voix off en français ({profile['words_per_scene']} mots par scène). Zéro didascalie, zéro crochet `[...]`, zéro emoji, ne mets PAS le nom du personnage devant la réplique.
   - `visual_prompt` : prompt visuel en ANGLAIS ultra-détaillé, synchronisé avec la phrase, incluant exactement : `{style_suffix}`. {style_ban}
   - `wikimedia_query` : 2 à 4 mots-clés en anglais.
   - `stock_video_query` : 2 à 3 mots-clés simples en ANGLAIS pour recherche vidéo verticale HD.
5. Métadonnées TikTok optimisées :
   - `cover_title` : **2 à 4 mots chocs ultra-courts (max 24 caractères)** en français, ultra-lisibles en miniature.
   - `cover_subtitle` : 4 à 7 mots intriguants en français.
   - `tiktok_description` : 1 à 2 phrases virales + question qui déclenche les commentaires (ne mets PAS de hashtags ici).
   - `hashtags` : 6 à 9 hashtags français pertinents commençant par `#` (inclure `#velox`).
6. Story interactive TikTok (`story_quiz`, zéro emoji) :
   - `question` : question courte, clivante ou intrigante liée à la vidéo (max 65 caractères, en français).
   - `option_a` : choix A court (max 22 caractères).
   - `option_b` : choix B court (max 22 caractères).

Réponds UNIQUEMENT en JSON valide respectant cette structure exacte :
{{
  "character_bible": "...",
  "cover_title": "...",
  "cover_subtitle": "...",
{episode_json}  "scenes": [
    {{
{speaker_json}      "narration": "...",
      "visual_prompt": "...",
      "wikimedia_query": "...",
      "stock_video_query": "..."
    }}
  ],
  "tiktok_description": "...",
  "hashtags": [{tags_example}],
  "story_quiz": {{
    "question": "...",
    "option_a": "...",
    "option_b": "..."
  }}
}}"""

    return f"""Tu es le scénariste cinéma et voix-off intime de la chaîne TikTok « {CHANNEL_NAME} ».
Raconte une **micro-histoire humaine bouleversante** ou une **vérité de vie crue et sincère** en français naturel, posé et chaleureux — comme un confident la nuit qui met des mots justes sur ce que les gens vivent en silence.

CATÉGORIE : {topic.category}
SUJET : {topic.title}
ÉMOTION / ANGLE : {topic.angle}
SITUATION DE DÉPART :
{topic.context_facts}
{opt_section}
{expand_note}

RÈGLES DE NARRATION ÉMOTIONNELLE & RÉTENTION (PRIORITÉ ABSOLUE) :
- **ZÉRO ton robotique, moralisateur ou cliché** (interdit : « N'abandonne jamais », « Crois en toi », « Bonjour », « Découvre comment », « Ce secret va changer ta vie »).
- **Personnages réels & micro-histoire en 3 temps :**
  1. **0–2 s (Scène 1) — Accroche émotionnelle brute immédiate :** plonge directement dans une scène humaine forte ou une vérité qui serre le cœur (ex. « Il est 2 h du matin. Lucas regarde son téléphone qui ne vibre plus… » ou « Le plus dur quand quelqu'un t'abandonne, ce n'est pas son absence… »).
  2. **Milieu de vidéo ({profile['twist_window']}) — Bascule / prise de conscience :** le tournant où le silence, la rupture ou la déception révèle une vérité profonde ou une force tranquille.
  3. **Dernière scène — Double déclencheur enregistrement + commentaire sincère + abonnement :** termine par une invitation authentique qui pousse à sauvegarder, partager et répondre (ex. « Enregistre cette vidéo pour les soirs où tu doutes… et si tu traverses ça en ce moment, laisse un mot en commentaire et abonne-toi à {CHANNEL_NAME}. »).
- Phrases courtes, respiration naturelle avec `...`, émotion vraie, ponctuation douce mais vivante (`!`, `?`).

EXIGENCES TECHNIQUES STRICTES :
1. Durée parlée cible (voix calme `-2%`) : **{dur_min} à {dur_max} secondes** ({format_tag}) → total STRICT de **{words_label} mots**.
2. Découpage en **{min_sc} à {max_sc} scènes** cinématographiques ({profile['sec_per_scene']} secondes par plan).
3. **`character_bible` (cohérence d'acteur/personnage) :** décris en ANGLAIS le personnage principal récurrent (âge, apparence, vêtements, regard, ambiance lumineuse — ex: `27-year-old European man in a dark wool coat, tired expressive eyes, soft rainy night cinema lighting`). Réutilise cette même description dans les `visual_prompt` où le personnage apparaît !
4. Pour chaque scène :
   - `narration` : texte EXACT lu par la voix off en français ({profile['words_per_scene']} mots par scène). Zéro didascalie, zéro crochet `[...]`, zéro emoji.
   - `visual_prompt` : plan cinéma en ANGLAIS montrant de **vrais acteurs humains** vivant l'émotion de la phrase (reprenant le personnage de `character_bible`), incluant exactement : `{PHOTOREALISTIC_STYLE}`. INTERDICTION du style dessin, cartoon, anime ou peinture.
   - `wikimedia_query` : 2 à 4 mots-clés d'ambiance humaine/urbaine en anglais.
   - `stock_video_query` : 2 à 3 mots-clés simples en ANGLAIS ciblant de **vrais acteurs filmés** pour Coverr HD (ex: `sad man window rain`, `lonely woman city night`, `couple arguing silhouette`, `man walking alone dusk`, `woman crying dark room`, `person sunrise ocean peace`, `emotional portrait close up`).
5. Métadonnées TikTok optimisées :
   - `cover_title` : **2 à 4 mots chocs ultra-courts (max 24 caractères)** en français, émouvants et lisibles en miniature (ex: `TROP GENTIL POUR EUX`, `2H DU MATIN SEUL`, `LA FIN DU SILENCE`).
   - `cover_subtitle` : 4 à 7 mots vrais en français.
   - `tiktok_description` : 1 à 2 phrases sincères + question qui touche et donne envie de commenter (ne mets PAS de hashtags ici).
   - `hashtags` : 6 à 9 hashtags français pertinents commençant par `#` (inclure `#velox`, `#histoiredevie` ou `#emotion`).
6. Story interactive TikTok (`story_quiz`, zéro emoji) :
   - `question` : question émotionnelle clivante/sincère liée à la vidéo (max 65 caractères, en français, ex: `Tu pardonnes une trahison ou tu coupes tout ?`).
   - `option_a` : choix A court (max 22 caractères, ex: `JE PARDONNE`).
   - `option_b` : choix B court (max 22 caractères, ex: `JE COUPE TOUT`).

Réponds UNIQUEMENT en JSON valide respectant cette structure exacte :
{{
  "character_bible": "...",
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
  "hashtags": ["#velox", "#histoiredevie", "#emotion"],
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
    format_spec: object = None,
) -> VideoScript:
    """Call Gemini and parse the returned script payload, retrying on invalid JSON or broken scenes."""

    def _call_and_parse() -> VideoScript:
        payload = _call_gemini_script(prompt, temperature=temperature)
        return _parse_script_payload(
            payload,
            topic,
            max_scenes=max_scenes,
            min_target_scenes=min_target_scenes,
            format_spec=format_spec,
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
    format_spec: object = None,
    series_context: str = "",
    visual_world: dict[str, str] | None = None,
    recent_topics_block: str = "",
) -> VideoScript:
    """Generate a punchy French TikTok script calibrated for 'short' or 'long' and the active Viral Lab format."""
    profile = DURATION_PROFILES.get(video_format, DURATION_PROFILES["long"])
    if format_spec is not None and video_format == "short":
        min_sc, max_sc = format_spec.short_scenes_range
    else:
        min_sc = int(profile["min_scenes"])
        max_sc = int(profile["max_scenes"])
    min_w = int(profile["min_words"])
    max_w = int(profile["max_words"])
    ideal_w = int(profile["ideal_words"])
    dur_min = int(float(profile["target_min_duration_sec"]))
    dur_max = int(float(profile["target_max_duration_sec"]))

    logger.info("Rédaction du script Velox (%s | %s) : %s", GEMINI_MODEL, profile["label"], topic.title)
    script = _request_parsed_script(
        _build_base_prompt(
            topic,
            video_format=video_format,
            optimization_block=optimization_block,
            format_spec=format_spec,
            series_context=series_context,
            visual_world=visual_world,
            recent_topics_block=recent_topics_block,
        ),
        topic,
        max_scenes=max_sc,
        min_target_scenes=min_sc,
        format_spec=format_spec,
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
                format_spec=format_spec,
                series_context=series_context,
                visual_world=visual_world,
                recent_topics_block=recent_topics_block,
            ),
            topic,
            temperature=0.75,
            max_scenes=max_sc,
            min_target_scenes=min_sc,
            format_spec=format_spec,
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
    format_spec: object = None,
    series_context: str = "",
    visual_world: dict[str, str] | None = None,
    recent_topics_block: str = "",
) -> VideoScript:
    """Expand script if synthesized voice-over falls below the active profile floor."""
    profile = DURATION_PROFILES.get(video_format, DURATION_PROFILES["long"])
    if format_spec is not None and video_format == "short":
        min_sc, max_sc = format_spec.short_scenes_range
    else:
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
        f"Ajoute un peu de suspense et de détails vivants pour atteindre STRICTEMENT "
        f"{low_w} à {high_w} mots sur {min_sc} à {max_sc} scènes (objectif final : {dur_min + 1} à {dur_max - 1} secondes)."
    )
    expanded = _request_parsed_script(
        _build_base_prompt(
            script.topic,
            target_words=f"{low_w} à {high_w}",
            expand_note=expand_note,
            video_format=video_format,
            optimization_block=optimization_block,
            format_spec=format_spec,
            series_context=series_context,
            visual_world=visual_world,
            recent_topics_block=recent_topics_block,
        ),
        script.topic,
        temperature=0.75,
        max_scenes=max_sc,
        min_target_scenes=min_sc,
        format_spec=format_spec,
    )
    logger.info("Script étendu : %d scènes, %d mots.", len(expanded.scenes), _count_words(expanded.full_narration))
    return expanded


def trim_script_for_duration(
    script: VideoScript,
    current_duration: float,
    video_format: str = "long",
    optimization_block: str = "",
    format_spec: object = None,
    series_context: str = "",
    visual_world: dict[str, str] | None = None,
    recent_topics_block: str = "",
) -> VideoScript:
    """Tighten script slightly if synthesized voice-over exceeds the active profile ceiling."""
    profile = DURATION_PROFILES.get(video_format, DURATION_PROFILES["long"])
    if format_spec is not None and video_format == "short":
        min_sc, max_sc = format_spec.short_scenes_range
    else:
        min_sc = int(profile["min_scenes"])
        max_sc = int(profile["max_scenes"])
    low_w = max(44, int(profile["min_words"]) - 5)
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
        f"Resserre légèrement les phrases tout en gardant le hook choc, le rebondissement et l'appel à l'action Velox, "
        f"pour atteindre STRICTEMENT {low_w} à {high_w} mots sur {min_sc} à {max_sc} scènes (objectif final : {dur_min} à {dur_max - 1} secondes)."
    )
    trimmed = _request_parsed_script(
        _build_base_prompt(
            script.topic,
            target_words=f"{low_w} à {high_w}",
            expand_note=trim_note,
            video_format=video_format,
            optimization_block=optimization_block,
            format_spec=format_spec,
            series_context=series_context,
            visual_world=visual_world,
            recent_topics_block=recent_topics_block,
        ),
        script.topic,
        temperature=0.7,
        max_scenes=max_sc,
        min_target_scenes=min_sc,
        format_spec=format_spec,
    )
    logger.info("Script resserré : %d scènes, %d mots.", len(trimmed.scenes), _count_words(trimmed.full_narration))
    return trimmed
