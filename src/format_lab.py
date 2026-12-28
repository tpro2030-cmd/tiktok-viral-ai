"""Velox Viral Lab — multi-format auto-explorer (EXPLORE -> LOCK-IN at 1 000 views)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from src.config import SERIES_STATE_FILE

PROMISING_VIEW_THRESHOLD: int = 500
BREAKOUT_VIEW_THRESHOLD: int = 1000


@dataclass(frozen=True)
class FormatSpec:
    """Complete creative, visual, audio, and editorial recipe for one viral TikTok format."""

    id: str
    name: str
    category: str
    badge_prefix: str
    prefer_stock_video: bool
    forbid_illustration: bool
    visual_style_suffix: str
    character_guidance: str
    story_rules: str
    topic_prompt_rules: str
    youtube_queries: tuple[str, ...]
    tts_voice: str
    tts_rate: str
    tts_pitch: str
    bgm_mood: str  # "upbeat" | "emotional_piano" | "suspense"
    subtitle_accent_bgr: str  # ASS BGR hex color code (&H00BBGGRR)
    default_hashtags: tuple[str, ...]
    short_scenes_range: tuple[int, int] = (8, 9)
    multi_voice: bool = False
    animate_characters: bool = False
    renderer: str = "standard"


VIRAL_FORMATS: tuple[FormatSpec, ...] = (
    FormatSpec(
        id="dark_psychology_fast",
        name="Psychologie Rapide & Captivante (Cinéma HD)",
        category="Psychologie",
        badge_prefix="PSYCHO VELOX",
        prefer_stock_video=True,
        forbid_illustration=True,
        multi_voice=False,
        animate_characters=False,
        renderer="standard",
        visual_style_suffix=(
            "ultra-realistic cinematic live-action film still, real human actor, shot on 35mm lens, "
            "shallow depth of field, moody high-contrast dark luxury lighting, natural film grain, "
            "hyper-detailed, 8k, vertical 9:16 composition, no text, no watermark"
        ),
        character_guidance=(
            "Suis STRICTEMENT l'univers visuel unique fourni pour cette vidéo (éclairage, décor, ambiance) "
            "et fournis en `stock_video_query` des requêtes simples en ANGLAIS (2 à 3 mots) DIFFÉRENTES "
            "pour chaque scène. Évite les clichés répétés ('dark suit', 'chess', 'luxury car') sauf si "
            "l'univers du jour le demande."
        ),
        story_rules=(
            "- **Format ultra-nerveux 20 à 25 secondes** : ZÉRO blabla, ZÉRO intro molle, chaque phrase claque !\n"
            "- **0–1.5 s (Scène 1) — Hook psychologique brutal :** interpelle directement "
            "(*« Quand quelqu'un t'humilie en public, ne te défends JAMAIS… »*, "
            "*« 3 secondes de silence suffisent pour faire craquer un menteur… »*, "
            "*« Voici le signe silencieux qu'une personne te jalouse en secret… »*).\n"
            "- **Scènes 2 à 7 — Rythme accéléré (6 à 8 mots par scène) :** déroule une technique ou vérité "
            "psychologique concrète, immédiatement applicable (biais cognitif, langage corporel inédit, "
            "négociation, dynamique sociale, défense contre la manipulation, charisme calme).\n"
            "- **Dernière scène — Chute choc + question clivante :** lance un débat rapide "
            "(*« Tu oserais utiliser ça ? OUI ou NON en commentaire — abonne-toi à Velox ! »*)."
        ),
        topic_prompt_rules=(
            "Propose 6 sujets viraux de psychologie humaine ultra-concrets et **100 % INÉDITS** "
            "(biais cognitifs, psychologie de l'attachement, négociation, signaux corporels méconnus, "
            "dynamique de groupe, force mentale, défense contre la manipulation, charisme calme, faux alliés). "
            "Chaque titre doit apporter un angle ou mécanisme NOUVEAU — jamais de redondance avec l'historique."
        ),
        youtube_queries=(
            "cognitive bias psychology facts mind #shorts",
            "social psychology persuasion human behavior #shorts",
            "subtle body language signs psychology #shorts",
            "emotional intelligence boundaries manipulation defense #shorts",
            "psychology negotiation respect confidence #shorts",
            "attachment psychology relationships truth #shorts",
        ),
        tts_voice="fr-FR-HenriNeural",
        tts_rate="+18%",
        tts_pitch="-4Hz",
        bgm_mood="fast_tension",
        subtitle_accent_bgr="&H0000D7FF",
        default_hashtags=("#velox", "#psychologie", "#psychologienoire", "#astuce", "#mental", "#pourtoi"),
        short_scenes_range=(8, 9),
    ),
    FormatSpec(
        id="sms_drama_imessage",
        name="Conversation SMS / iMessage Dramatique",
        category="SMS & Drame",
        badge_prefix="VELOX SMS",
        prefer_stock_video=True,
        forbid_illustration=True,
        multi_voice=True,
        animate_characters=False,
        renderer="sms",
        visual_style_suffix="rainy moody night city street bokeh background, vertical 9:16",
        character_guidance="Échange SMS hyper réaliste entre 2 personnes (homme/femme) sans artefact IA.",
        story_rules=(
            "- **Conversation SMS style iMessage (7 à 8 messages ultra-courts)** : trahison, secret découvert, rupture, mensonge ou sacrifice.\n"
            "- **Message 1 (0–1 s)** : claque émotionnelle immédiate (jamais 'Salut ça va ?').\n"
            "- **Twist brutal sur les derniers messages** + question clivante qui force les commentaires (*« Qui a tort : LUI ou ELLE ? »*)."
        ),
        topic_prompt_rules=(
            "Propose 6 scénarios ultra-addictifs de **conversations SMS dramatiques** "
            "(trahison de couple, secret découvert sur le téléphone, mensonge du meilleur ami, veille de mariage, "
            "sacrifice d'un parent, mauvais numéro). Chaque titre doit donner envie de lire jusqu'au dernier SMS."
        ),
        youtube_queries=(
            "texting story plot twist drama #shorts",
            "fake text message betrayal story #shorts",
        ),
        tts_voice="fr-FR-DeniseNeural",
        tts_rate="+22%",
        tts_pitch="+6Hz",
        bgm_mood="fast_tension",
        subtitle_accent_bgr="&H0000D7FF",
        default_hashtags=("#velox", "#sms", "#histoire", "#trahison", "#discussion", "#pourtoi"),
        short_scenes_range=(7, 8),
    ),
    FormatSpec(
        id="would_you_rather_5s",
        name="Dilemme Impossible / Tu Préfères (Chrono 5s)",
        category="Dilemme & Débat",
        badge_prefix="TU PREFERES",
        prefer_stock_video=False,
        forbid_illustration=True,
        multi_voice=False,
        animate_characters=False,
        renderer="dilemma",
        visual_style_suffix="bold split screen red and blue game show card vertical 9:16",
        character_guidance="Cartes graphiques Split-Screen Rouge vs Bleu ultra-lisibles avec chrono animé.",
        story_rules=(
            "- **3 dilemmes 'Tu Préfères' impossibles** de plus en plus difficiles (amour, argent, loyauté, vérité).\n"
            "- **Chrono 4–5 s** avec bips sonores avant la révélation des pourcentages.\n"
            "- **Objectif #1 :** déclencher un maximum de commentaires (*« 100 % Bleu ! »* / *« Rouge sans hésiter ! »*)."
        ),
        topic_prompt_rules=(
            "Propose 6 thèmes viraux de **dilemmes impossibles / Tu Préfères** "
            "(argent vs loyauté, amour vs carrière, vérité qui fait mal vs mensonge qui protège, pouvoir sombre, choix de vie)."
        ),
        youtube_queries=(
            "would you rather hard choices psychology #shorts",
            "impossible dilemmas quiz #shorts",
        ),
        tts_voice="fr-FR-HenriNeural",
        tts_rate="+8%",
        tts_pitch="+4Hz",
        bgm_mood="upbeat",
        subtitle_accent_bgr="&H00FFE600",
        default_hashtags=("#velox", "#tupreferes", "#dilemme", "#debat", "#choix", "#pourtoi"),
        short_scenes_range=(3, 3),
    ),
    FormatSpec(
        id="talking_fruits_3d",
        name="Fruits & Aliments Parlants 3D (Pixar)",
        category="Fruits Parlants 3D",
        badge_prefix="PAROLE D'ALIMENT",
        prefer_stock_video=False,
        forbid_illustration=False,
        visual_style_suffix=(
            "cute expressive anthropomorphic 3D Pixar-style fruit or food character with big glossy eyes "
            "and expressive talking mouth, cinematic studio lighting, vibrant subsurface scattering, "
            "shallow depth of field, octane render, vertical 9:16 composition, no text, no watermark"
        ),
        character_guidance=(
            "Décris en ANGLAIS le fruit/aliment anthropomorphe récurrent (ex: `expressive cute 3D Pixar avocado "
            "character with big glossy eyes, tiny arms, warm expressive mouth, soft kitchen sunlight`) "
            "et réutilise-le dans CHAQUE `visual_prompt` avec des poses/émotions différentes (surpris, sérieux, souriant, inquiet)."
        ),
        story_rules=(
            "- **Voix à la 1re personne (« Je suis… »)** : le fruit, le légume ou l'aliment parle DIRECTEMENT à la caméra !\n"
            "- **0–2 s (Scène 1)** : interpellation drôle et choc (*« Arrête de me manger n'importe comment ! Je suis l'avocat… »* ou *« Tu me jettes tous les matins alors que je suis la meilleure partie… »*).\n"
            "- **Corps** : révèle 2 à 3 secrets vrais, surprenants ou utiles sur ce que tu fais au corps / au cerveau, avec un ton vif, attachant et complice.\n"
            "- **Dernière scène** : déclencheur de commentaire viral (*« Dis en commentaire quel aliment tu veux entendre demain — et abonne-toi à Velox ! »*)."
        ),
        topic_prompt_rules=(
            "Propose 6 concepts viraux de **fruits, légumes ou aliments du quotidien qui parlent en 3D Pixar** "
            "(avocat, banane, citron, ail, café, chocolat noir, miel, œuf, tomate, gingembre, etc.) et révèlent un secret "
            "choc ou une vérité méconnue sur la santé, le sommeil, l'énergie ou le corps humain. "
            "Chaque titre doit donner envie de cliquer immédiatement."
        ),
        youtube_queries=(
            "talking fruit health facts 3d animation #shorts",
            "foods that speak benefits secrets #shorts",
        ),
        tts_voice="fr-FR-HenriNeural",
        tts_rate="+6%",
        tts_pitch="+6Hz",
        bgm_mood="upbeat",
        subtitle_accent_bgr="&H0000FFAA",  # Bright lime-mint green (BGR)
        default_hashtags=("#velox", "#fruitsparlants", "#animation3d", "#sante", "#astuce", "#pourtoi"),
        short_scenes_range=(6, 7),
        animate_characters=True,
    ),
    FormatSpec(
        id="arcane_series_dialogue",
        name="Mini-Série 3D Style Arcane (Dialogue Multi-Voix)",
        category="Série 3D Arcane",
        badge_prefix="VELOXIA EPISODE",
        prefer_stock_video=False,
        forbid_illustration=False,
        multi_voice=True,
        animate_characters=True,
        visual_style_suffix=(
            "stylized 3D painted animation film still, Arcane Fortiche and Spider-Verse art style, "
            "expressive gritty painterly skin textures, dramatic moody teal and warm amber cinematic rim lighting, "
            "shallow depth of field, vertical 9:16 composition, no text, no watermark"
        ),
        character_guidance=(
            "Réutilise MOT POUR MOT les descriptions anglaises fixes de Kaël (`hero`), Dario (`villain`) "
            "et Lyra (`ally`) issues de la bible de série dans chaque `visual_prompt` selon qui apparaît à l'écran. "
            "RÈGLE ABSOLUE POUR LE LIP-SYNC : pour chaque scène parlée (`hero`, `villain`, `ally`), "
            "écris **`SOLO PORTRAIT — ONLY ONE SINGLE CHARACTER IN FRAME`** (JAMAIS deux visages côte à côte !), "
            "cadré en **medium close-up portrait facing forward or 3/4 view with clear unobstructed eyes and mouth, "
            "well-lit face, centered head** (évite les plans de dos, profils complets, lunettes trop sombres ou visages masqués)."
        ),
        story_rules=(
            "- **Dialogue cinématographique tendu multi-personnages** (façon série virale 3D *Arcane* / *RayFruits*) !\n"
            "- **Chaque scène DOIT préciser `speaker`** parmi `hero` (Kaël), `villain` (Dario), `ally` (Lyra) ou `narrator`.\n"
            "- **ALTERNANCE STRICTE DES VOIX :** JAMAIS 2 scènes consécutives avec le même `speaker` ! Utilise obligatoirement les 3 voix (`villain`, `hero`, `ally`) et au maximum **1 seule scène `narrator`** (idéalement **0** pour que chaque plan montre un vrai personnage qui parle !).\n"
            "- **Répliques ultra-naturelles, courtes, cinglantes ou sarcastiques** (pauses `...`, tension dramatique — ex: *« J'ai jamais ressenti la moindre douleur de ma vie… »*).\n"
            "- **0–2 s (Scène 1)** : balance direct une réplique choc en pleine confrontation !\n"
            "- **Dernière scène** : **CLIFFHANGER BRUTAL** + CTA série (*« Commente SUITE pour l'épisode suivant et abonne-toi à Velox ! »*)."
        ),
        topic_prompt_rules=(
            "Propose 6 idées d'**épisodes de mini-série sombre style Arcane** dans la cité de Veloxia "
            "(confrontations entre Kaël le jeune rebelle au don mystérieux, Dario le boss arrogant du Syndicat, "
            "et Lyra l'alliée mystérieuse) : interrogatoire glacé, marché interdit, trahison, révélation d'un pouvoir "
            "caché, test mortel, fuite sous néons. Chaque épisode doit finir sur un **cliffhanger addictif**."
        ),
        youtube_queries=(
            "arcane style 3d animation story twist #shorts",
            "animated dystopian series episode cliffhanger #shorts",
        ),
        tts_voice="fr-FR-RemyMultilingualNeural",
        tts_rate="+1%",
        tts_pitch="-1Hz",
        bgm_mood="suspense",
        subtitle_accent_bgr="&H0000D7FF",  # Gold (BGR)
        default_hashtags=("#velox", "#veloxia", "#animation", "#arcane", "#serie", "#pourtoi"),
        short_scenes_range=(6, 7),
    ),
    FormatSpec(
        id="anime_story",
        name="Micro-Histoire Anime Cinéma",
        category="Anime & Histoire",
        badge_prefix="ANIME VELOX",
        prefer_stock_video=False,
        forbid_illustration=False,
        animate_characters=True,
        visual_style_suffix=(
            "cinematic Japanese anime film still, Makoto Shinkai and MAPPA style, "
            "expressive anime character, dramatic twilight sky lighting, glowing reflections, "
            "rich atmospheric depth, ultra-detailed anime art, vertical 9:16 composition, no text, no watermark"
        ),
        character_guidance=(
            "Décris en ANGLAIS le protagoniste anime récurrent (cheveux, veste, regard, éclairage — ex: "
            "`young Japanese-style anime boy with messy dark hair, dark hoodie, expressive amber eyes, neon rain night`) "
            "et réutilise-le dans chaque `visual_prompt` pour garantir la continuité."
        ),
        story_rules=(
            "- **Micro-histoire style film d'animation japonais** : poétique, visuelle, intense, avec une bascule émotionnelle forte.\n"
            "- **0–2 s (Scène 1)** : plonge directement dans une scène iconique (*« Chaque soir à 19h12, Ren laissait une place vide dans le métro… »*).\n"
            "- **Milieu** : un twist ou une révélation bouleversante.\n"
            "- **Dernière scène** : fin ouverte ou leçon mémorable + CTA (*« Tu veux la suite en Partie 2 ? Commente OUI et abonne-toi à Velox ! »*)."
        ),
        topic_prompt_rules=(
            "Propose 6 concepts originaux de **micro-histoires façon film d'anime japonais** "
            "(amitié perdue, dernier message avant un départ, promesse sous la pluie, sacrifice silencieux, "
            "paradoxe du temps, étranger mystérieux) avec des personnages attachants et un twist fort."
        ),
        youtube_queries=(
            "sad anime short story life lesson #shorts",
            "emotional anime story twist #shorts",
        ),
        tts_voice="fr-FR-RemyMultilingualNeural",
        tts_rate="+0%",
        tts_pitch="-2Hz",
        bgm_mood="emotional_piano",
        subtitle_accent_bgr="&H00FFE600",  # Electric sky cyan (BGR)
        default_hashtags=("#velox", "#anime", "#histoireanime", "#emotion", "#mangas", "#pourtoi"),
        short_scenes_range=(8, 9),
    ),
    FormatSpec(
        id="pixar_3d_fable",
        name="Fable & Histoire 3D Pixar",
        category="Fable 3D Pixar",
        badge_prefix="FABLE 3D",
        prefer_stock_video=False,
        forbid_illustration=False,
        animate_characters=True,
        visual_style_suffix=(
            "heartwarming 3D Pixar Disney animated movie still, expressive stylized 3D character, "
            "warm golden hour cinematic lighting, rich textures, emotional depth of field, "
            "feature film quality CGI, vertical 9:16 composition, no text, no watermark"
        ),
        character_guidance=(
            "Décris en ANGLAIS le personnage principal 3D Pixar (animal, enfant ou petit robot — ex: "
            "`adorable small weathered 3D Pixar robot with big glowing blue eyes and worn yellow scarf`) "
            "et réutilise-le dans chaque `visual_prompt`."
        ),
        story_rules=(
            "- **Fable courte façon court-métrage Pixar** : simple, touchante, universelle (enfants et adultes adorent).\n"
            "- **0–2 s (Scène 1)** : présente le personnage et sa situation injuste ou touchante.\n"
            "- **Milieu** : un acte inattendu ou une rencontre qui change tout.\n"
            "- **Dernière scène** : morale courte et frappante + CTA (*« Enregistre cette histoire et partage-la à quelqu'un qui compte. Abonne-toi à Velox ! »*)."
        ),
        topic_prompt_rules=(
            "Propose 6 concepts de **fables originales en animation 3D style Pixar** mettant en scène un personnage "
            "mémorable (vieux chien fidèle, petit robot oublié, horloger solitaire, oiseau qui ne savait pas voler, "
            "lampadaire qui éclairait une rue vide) avec une morale émotionnelle universelle."
        ),
        youtube_queries=(
            "pixar style 3d short story moral #shorts",
            "heartwarming 3d animated fable #shorts",
        ),
        tts_voice="fr-FR-VivienneMultilingualNeural",
        tts_rate="-1%",
        tts_pitch="+0Hz",
        bgm_mood="emotional_piano",
        subtitle_accent_bgr="&H0000D7FF",  # Warm gold (BGR)
        default_hashtags=("#velox", "#fable", "#pixar3d", "#histoiretouchante", "#animation3d", "#pourtoi"),
        short_scenes_range=(8, 9),
    ),
    FormatSpec(
        id="serial_thriller_part",
        name="Histoire à Suite / Cliffhanger (Partie 1)",
        category="Thriller Partie 1",
        badge_prefix="HISTOIRE PARTIE 1",
        prefer_stock_video=True,
        forbid_illustration=True,
        visual_style_suffix=(
            "ultra-realistic cinematic thriller movie still, real human actor, shot on 35mm lens, "
            "dramatic chiaroscuro lighting, tense shadows, suspenseful atmosphere, hyper-detailed, "
            "8k, vertical 9:16 composition, no text, no watermark"
        ),
        character_guidance=(
            "Décris en ANGLAIS le protagoniste humain réaliste du thriller (ex: "
            "`30-year-old European woman in dark raincoat holding a glowing smartphone, tense wide eyes, rainy alley`) "
            "et cible en `stock_video_query` des vrais acteurs filmés sous tension (ex: `scared woman dark hallway`, `man running night street`, `phone message dark room`)."
        ),
        story_rules=(
            "- **Thriller à suspense en série (PARTIE 1)** qui s'arrête pile sur un **cliffhanger** impossible à ignorer !\n"
            "- **0–2 s (Scène 1)** : événement impossible ou alerte glaçante (*« À 3h14, mon propre numéro m'a appelé… »*).\n"
            "- **Montée en tension** : 2 indices de plus en plus inquiétants.\n"
            "- **Dernière scène** : COUPE AU PIRE MOMENT et demande explicitement la suite (*« Il a ouvert la porte… et ce qu'il y avait dedans change tout. Commente PARTIE 2 et abonne-toi à Velox pour la suite ! »*)."
        ),
        topic_prompt_rules=(
            "Propose 6 concepts de **thrillers mystérieux réalistes format 'Partie 1'** conçus pour créer une suite "
            "(message reçu de son propre numéro, porte cachée dans un nouvel appartement, inconnu présent sur toutes "
            "ses vieilles photos, appel d'urgence d'une station vide, carnet trouvé dans le grenier). "
            "Zéro surnaturel enfantin : du suspense psychologique réaliste ultra addictif."
        ),
        youtube_queries=(
            "creepy true story mystery part 1 #shorts",
            "scary thriller story cliffhanger #shorts",
        ),
        tts_voice="fr-FR-HenriNeural",
        tts_rate="+4%",
        tts_pitch="-4Hz",
        bgm_mood="suspense",
        subtitle_accent_bgr="&H003366FF",  # Tense cinema crimson-orange (BGR)
        default_hashtags=("#velox", "#partie1", "#thriller", "#mystere", "#histoiresuspense", "#pourtoi"),
        short_scenes_range=(9, 11),
    ),
    FormatSpec(
        id="quiz_brain_challenge",
        name="Défi / Quiz Mental 5 Secondes",
        category="Quiz & Défi",
        badge_prefix="DEFI 98%",
        prefer_stock_video=False,
        forbid_illustration=False,
        visual_style_suffix=(
            "dramatic glowing 3D visual riddle illustration, crisp high-contrast cinematic lighting, "
            "intriguing mysterious objects in sharp focus, sleek dark obsidian studio backdrop, "
            "hyper-detailed 8k CGI, vertical 9:16 composition, no text, no watermark"
        ),
        character_guidance=(
            "Décris en ANGLAIS l'objet ou le décor énigmatique central récurrent (ex: "
            "`three mysterious antique wooden doors glowing softly in a dark moody hall, cinematic lighting`) "
            "pour garder le même univers visuel du début à la fin du défi."
        ),
        story_rules=(
            "- **Défi interactif viral** : force le spectateur à réfléchir, mettre pause et commenter son score !\n"
            "- **0–2 s (Scène 1)** : défi direct (*« 98 % des gens ratent cette énigme en moins de 5 secondes… »*).\n"
            "- **Milieu** : pose la scène clairement, puis **compte à rebours explicite** (*« Tu as 3… 2… 1… »*).\n"
            "- **Dernière scène** : révèle la réponse logique surprenante + piège à commentaires (*« Tu avais trouvé ou tu t'es fait piéger ? Écris OUI ou NON en commentaire et abonne-toi à Velox ! »*)."
        ),
        topic_prompt_rules=(
            "Propose 6 **énigmes logiques, pièges visuels ou défis mentaux courts** ultra viraux "
            "(détective, portes piégées, paradoxe du menteur, logique du quotidien, choix de survie) "
            "avec une solution 100 % logique, surprenante et indiscutable en 35 secondes."
        ),
        youtube_queries=(
            "riddle 99 percent fail challenge #shorts",
            "brain teaser detective puzzle #shorts",
        ),
        tts_voice="fr-FR-HenriNeural",
        tts_rate="+7%",
        tts_pitch="+3Hz",
        bgm_mood="upbeat",
        subtitle_accent_bgr="&H0000D7FF",  # Gold (BGR)
        default_hashtags=("#velox", "#quiz", "#enigme", "#defi", "#test", "#pourtoi"),
        short_scenes_range=(8, 9),
    ),
    FormatSpec(
        id="mindblowing_3d_pov",
        name="Simulation 3D / POV 'Et Si...'",
        category="Simulation 3D",
        badge_prefix="SIMULATION 3D",
        prefer_stock_video=False,
        forbid_illustration=False,
        visual_style_suffix=(
            "hyper-realistic 3D CGI scientific visualization and cinematic simulation, dramatic volumetric lighting, "
            "epic futuristic scale, photoreal Unreal Engine 5 quality, ultra-detailed, 8k, "
            "vertical 9:16 composition, no text, no watermark"
        ),
        character_guidance=(
            "Décris en ANGLAIS l'environnement ou sujet central en 3D hyper-réaliste (ex: "
            "`glowing translucent 3D human body anatomy and brain inside dark sci-fi laboratory, volumetric cyan light`) "
            "pour maintenir la cohérence visuelle sur toutes les scènes."
        ),
        story_rules=(
            "- **Simulation scientifique ou POV immersif 'Et si…'** heure par heure / étape par étape !\n"
            "- **0–2 s (Scène 1)** : promesse spectaculaire (*« Voici exactement ce qui arrive à ton corps après 72 heures sans dormir… »* ou *« Et si la gravité disparaissait pendant 5 secondes… »*).\n"
            "- **Corps** : progression rapide par paliers (après 1h, après 24h, après 72h… / seconde 1, seconde 3, seconde 5…).\n"
            "- **Dernière scène** : fait final vertigineux + question (*« Combien de temps tu tiendrais ? Dis-le en commentaire et abonne-toi à Velox ! »*)."
        ),
        topic_prompt_rules=(
            "Propose 6 concepts de **simulations 3D hyper-visuelles 'Et si…' / 'Voici ce qui arrive quand…'** "
            "(corps humain sans eau/sommeil/sucre, chute dans un trou noir, Terre sans oxygène 5 secondes, "
            "plongée dans la fosse des Mariannes, ville abandonnée depuis 100 ans)."
        ),
        youtube_queries=(
            "what happens to your body 3d simulation #shorts",
            "what if earth 5 seconds 3d animation #shorts",
        ),
        tts_voice="fr-FR-HenriNeural",
        tts_rate="+5%",
        tts_pitch="+0Hz",
        bgm_mood="suspense",
        subtitle_accent_bgr="&H00FFFF00",  # Electric cyan (BGR)
        default_hashtags=("#velox", "#simulation3d", "#etsi", "#science", "#corpshumain", "#pourtoi"),
        short_scenes_range=(8, 9),
    ),
    FormatSpec(
        id="emotional_actors",
        name="Micro-Histoire Humaine (Acteurs Réels)",
        category="Histoires de vie",
        badge_prefix="HISTOIRE VELOX",
        prefer_stock_video=True,
        forbid_illustration=True,
        visual_style_suffix=(
            "ultra-realistic cinematic live-action film still, real human actor, shot on 35mm lens, "
            "shallow depth of field, warm moody cinematic lighting, natural film grain, "
            "hyper-detailed, 8k, vertical 9:16 composition, no text, no watermark"
        ),
        character_guidance=(
            "Décris en ANGLAIS le personnage humain récurrent (âge, tenue, expression, lumière cinéma) "
            "et fournis en `stock_video_query` des mots-clés simples ciblant de vrais acteurs filmés (Coverr HD)."
        ),
        story_rules=(
            "- **Micro-histoire humaine sincère & touchante** (rupture, solitude, déception, respect de soi, guérison).\n"
            "- **0–2 s (Scène 1)** : accroche brute immédiate (pas de « Bonjour », pas de citation cliché).\n"
            "- **Milieu** : tournant émotionnel fort.\n"
            "- **Dernière scène** : déclencheur d'enregistrement + commentaire sincère + abonnement Velox."
        ),
        topic_prompt_rules=(
            "Propose 6 **micro-histoires humaines profondes** (rupture, abandon, solitude, sacrifices silencieux, "
            "respect de soi, bonheur retrouvé) portées par un personnage réaliste du quotidien."
        ),
        youtube_queries=(
            "heartbreak emotional truth life lesson #shorts",
            "emotional short life story moral #shorts",
        ),
        tts_voice="fr-FR-RemyMultilingualNeural",
        tts_rate="-2%",
        tts_pitch="-3Hz",
        bgm_mood="emotional_piano",
        subtitle_accent_bgr="&H0000D7FF",  # Gold (BGR)
        default_hashtags=("#velox", "#histoiredevie", "#emotion", "#rupture", "#veritedevie", "#pourtoi"),
        short_scenes_range=(9, 11),
    ),
)

FORMAT_BY_ID: dict[str, FormatSpec] = {spec.id: spec for spec in VIRAL_FORMATS}


def get_format_spec(format_id: str) -> FormatSpec | None:
    """Return the FormatSpec matching `format_id`, or None if unknown."""
    return FORMAT_BY_ID.get((format_id or "").strip().lower())


def summarize_format_leaderboard(
    analytics_data: dict[str, Any] | None,
    history: Sequence[dict[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    """Aggregate run counts and real TikTok view/score metrics per Viral Lab format."""
    stats: dict[str, dict[str, Any]] = {
        spec.id: {
            "name": spec.name,
            "runs_in_history": 0,
            "tracked_videos": 0,
            "max_views": 0,
            "avg_views": 0.0,
            "best_score": 0.0,
            "last_tested_idx": -1,
            "_views_sum": 0,
        }
        for spec in VIRAL_FORMATS
    }

    for idx, entry in enumerate(history or []):
        if not isinstance(entry, dict):
            continue
        fid = str(entry.get("format_id", "") or "").strip().lower()
        if fid in stats:
            stats[fid]["runs_in_history"] += 1
            stats[fid]["last_tested_idx"] = idx

    videos = (analytics_data or {}).get("videos", []) if isinstance(analytics_data, dict) else []
    for video in videos:
        if not isinstance(video, dict):
            continue
        fid = str(video.get("format_id", "") or "").strip().lower()
        if fid not in stats:
            continue
        try:
            views = max(0, int(video.get("view_count") or 0))
        except (TypeError, ValueError):
            views = 0
        try:
            score = float(video.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        row = stats[fid]
        row["tracked_videos"] += 1
        row["_views_sum"] += views
        row["max_views"] = max(row["max_views"], views)
        row["best_score"] = max(row["best_score"], score)

    result: dict[str, dict[str, Any]] = {}
    for fid, row in stats.items():
        views_sum = row.pop("_views_sum")
        tracked = row["tracked_videos"]
        row["avg_views"] = round(views_sum / tracked, 1) if tracked else 0.0
        result[fid] = row
    return result


def choose_format_for_run(
    analytics_data: dict[str, Any] | None,
    history: Sequence[dict[str, Any]] | None,
    forced_format: str = "auto",
    utc_hour: int | None = None,
) -> tuple[FormatSpec, dict[str, Any]]:
    """Select next format: LOCK-IN at 1 000 views; EXPLORE uses 3-slot 0€ daily mix (SMS/Dilemma day, VELOXIA evening)."""
    hist_list = list(history or [])
    leaderboard = summarize_format_leaderboard(analytics_data, hist_list)
    hour = datetime.now(timezone.utc).hour if utc_hour is None else int(utc_hour)

    all_videos = (analytics_data or {}).get("videos", []) if isinstance(analytics_data, dict) else []
    max_views_overall = max(
        (int(v.get("view_count") or 0) for v in all_videos if isinstance(v, dict)),
        default=0,
    )

    forced = (forced_format or "auto").strip().lower()
    if forced in FORMAT_BY_ID:
        chosen = FORMAT_BY_ID[forced]
        return chosen, {
            "mode": "manual",
            "reason": f"Format forcé manuellement : {chosen.id}",
            "winning_format_id": "",
            "max_views_overall": max_views_overall,
            "leaderboard": leaderboard,
        }

    # Find last used lab format so exploration never repeats the exact same format twice in a row
    last_format_id = ""
    for entry in reversed(hist_list):
        if isinstance(entry, dict):
            fid = str(entry.get("format_id", "") or "").strip().lower()
            if fid in FORMAT_BY_ID:
                last_format_id = fid
                break

    # 1. LOCK-IN MODE: at least one lab format crossed 1 000 views!
    breakout_candidates = [
        (fid, row)
        for fid, row in leaderboard.items()
        if row["max_views"] >= BREAKOUT_VIEW_THRESHOLD
    ]
    if breakout_candidates:
        breakout_candidates.sort(
            key=lambda kv: (kv[1]["max_views"], kv[1]["avg_views"], kv[1]["best_score"]),
            reverse=True,
        )
        winner_id, winner_row = breakout_candidates[0]
        # 4 out of 5 runs scale the winning format; 1 out of 5 tests another format for upside discovery
        if len(hist_list) % 5 != 0:
            chosen = FORMAT_BY_ID[winner_id]
            return chosen, {
                "mode": "lock_in",
                "reason": (
                    f"Format gagnant verrouillé ({winner_row['max_views']} vues >= {BREAKOUT_VIEW_THRESHOLD})"
                ),
                "winning_format_id": winner_id,
                "max_views_overall": max_views_overall,
                "leaderboard": leaderboard,
            }
        others = [s for s in VIRAL_FORMATS if s.id != winner_id]
        others.sort(key=lambda s: (leaderboard[s.id]["runs_in_history"] > 0, leaderboard[s.id]["last_tested_idx"]))
        chosen = others[0]
        return chosen, {
            "mode": "lock_in",
            "reason": f"Test bonus 1/5 (gagnant principal : {winner_id} à {winner_row['max_views']} vues)",
            "winning_format_id": winner_id,
            "max_views_overall": max_views_overall,
            "leaderboard": leaderboard,
        }

    # 2. EXPLORE MODE (user-approved flagship format across all 3 daily slots):
    # Accelerated, fluid, captivating Psychology Cinema HD (20-26s, 0 GPU, 128 BPM)
    if "dark_psychology_fast" in FORMAT_BY_ID:
        chosen = FORMAT_BY_ID["dark_psychology_fast"]
        return chosen, {
            "mode": "explore",
            "reason": "Format principal Velox : Psychologie Rapide & Captivante (20–26 s, Cinéma HD, 0 GPU)",
            "winning_format_id": "",
            "max_views_overall": max_views_overall,
            "leaderboard": leaderboard,
        }

    # Fallback rotation across remaining zero-GPU untested formats
    untested = [
        spec for spec in VIRAL_FORMATS
        if leaderboard[spec.id]["runs_in_history"] == 0 and not spec.animate_characters
    ]
    if untested:
        chosen = untested[0]
        tested_count = len(VIRAL_FORMATS) - len(untested)
        return chosen, {
            "mode": "explore",
            "reason": (
                f"Exploration 0-GPU {tested_count + 1}/{len(VIRAL_FORMATS)} "
                f"(record actuel {max_views_overall} / cible {BREAKOUT_VIEW_THRESHOLD} vues)"
            ),
            "winning_format_id": "",
            "max_views_overall": max_views_overall,
            "leaderboard": leaderboard,
        }

    # Promising formats (500-999 views) extra boost
    promising = [
        (fid, row)
        for fid, row in leaderboard.items()
        if PROMISING_VIEW_THRESHOLD <= row["max_views"] < BREAKOUT_VIEW_THRESHOLD and fid != last_format_id
    ]
    if promising and len(hist_list) % 2 == 0:
        promising.sort(key=lambda kv: (kv[1]["max_views"], kv[1]["best_score"]), reverse=True)
        chosen_id, row = promising[0]
        chosen = FORMAT_BY_ID[chosen_id]
        return chosen, {
            "mode": "explore",
            "reason": f"Boost format prometteur ({row['max_views']} vues >= {PROMISING_VIEW_THRESHOLD})",
            "winning_format_id": "",
            "max_views_overall": max_views_overall,
            "leaderboard": leaderboard,
        }

    candidates = [spec for spec in VIRAL_FORMATS if spec.id != last_format_id] or list(VIRAL_FORMATS)
    candidates.sort(key=lambda s: leaderboard[s.id]["last_tested_idx"])
    chosen = candidates[0]
    return chosen, {
        "mode": "explore",
        "reason": f"Rotation exploration (record {max_views_overall} / cible {BREAKOUT_VIEW_THRESHOLD} vues)",
        "winning_format_id": "",
        "max_views_overall": max_views_overall,
        "leaderboard": leaderboard,
    }


def _default_series_state() -> dict[str, Any]:
    return {
        "series_title": "VELOXIA",
        "hashtag": "#veloxia",
        "premise": "Dans la cité sombre de Veloxia, chaque habitant naît avec une anomalie cachée — mais ceux dont le don dérange le Syndicat sont traqués.",
        "next_episode": 1,
        "characters": {
            "hero": {
                "name": "Kaël",
                "voice_role": "hero",
                "visual": "pale 19-year-old boy with messy jet-black hair and a distinct silver-white front streak, dark tired eyes, subtle freckles, worn charcoal t-shirt, slight scars on knuckles",
            },
            "villain": {
                "name": "Dario",
                "voice_role": "villain",
                "visual": "imposing 45-year-old syndicate boss with slicked-back dark graying hair, trimmed gray goatee, amber-tinted aviator sunglasses, burgundy leather jacket over black shirt, gold chain, arrogant wide grin",
            },
            "ally": {
                "name": "Lyra",
                "voice_role": "ally",
                "visual": "sharp 22-year-old woman with short dark-teal bob hair, subtle cheek scar, dark tactical trench coat, intense glowing amber eyes",
            },
        },
        "episodes": [],
    }


def load_series_state(path: Path = SERIES_STATE_FILE) -> dict[str, Any]:
    """Load persistent VELOXIA series state (characters + episode continuity)."""
    if not path.exists():
        return _default_series_state()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            base = _default_series_state()
            base.update(raw)
            if not isinstance(base.get("characters"), dict):
                base["characters"] = _default_series_state()["characters"]
            if not isinstance(base.get("episodes"), list):
                base["episodes"] = []
            try:
                base["next_episode"] = max(1, int(base.get("next_episode") or 1))
            except (TypeError, ValueError):
                base["next_episode"] = len(base["episodes"]) + 1
            return base
    except (json.JSONDecodeError, OSError):
        pass
    return _default_series_state()


def record_series_episode(
    episode_num: int,
    title: str,
    summary: str,
    cliffhanger: str,
    path: Path = SERIES_STATE_FILE,
) -> dict[str, Any]:
    """Append a completed series episode and advance next_episode counter."""
    state = load_series_state(path)
    episodes = list(state.get("episodes") or [])
    episodes.append(
        {
            "episode": int(episode_num),
            "title": str(title or "").strip(),
            "summary": str(summary or "").strip(),
            "cliffhanger": str(cliffhanger or "").strip(),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    state["episodes"] = episodes[-30:]
    state["next_episode"] = max(int(state.get("next_episode", 1)), int(episode_num) + 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return state


PSYCHOLOGY_SUBTHEMES: tuple[tuple[str, str], ...] = (
    (
        "Biais cognitifs du quotidien",
        "effet Halo, biais de confirmation, effet Benjamin Franklin, effet Zeigarnik, effet Spotlight, effet Barnum",
    ),
    (
        "Psychologie de l'attachement & séduction",
        "distance émotionnelle, effet de rareté, signaux involontaires d'intérêt, psychologie de la rupture",
    ),
    (
        "Négociation & persuasion éthique",
        "effet d'ancrage, effet leurre, pied-dans-la-porte, poser un refus ferme sans culpabiliser",
    ),
    (
        "Micro-expressions & signaux corporels inédits",
        "orientation des pieds, rythme de clignement, micro-tension des épaules, débit de voix — SANS répéter le regard fixe ou triangulaire",
    ),
    (
        "Dynamique de groupe & influence sociale",
        "effet spectateur, conformisme d'Asch, capter l'attention en réunion sans élever la voix",
    ),
    (
        "Force mentale & anti-auto-sabotage",
        "procrastination émotionnelle, syndrome de l'imposteur, recadrage cognitif en 10 secondes",
    ),
    (
        "Défense contre la manipulation subtile",
        "gaslighting, culpabilisation passive-agressive, love bombing, triangulation — avec parade concrète",
    ),
    (
        "Mémoire, attention & influence invisible",
        "effet de primauté et de récence, pourquoi le cerveau obsède sur les tâches inachevées, ancrage sensoriel",
    ),
    (
        "Charisme calme & prise de parole",
        "pouvoir de la question ouverte, pause maîtrisée, gérer le stress instantanément",
    ),
    (
        "Amitié, loyauté & faux alliés",
        "test de la bonne nouvelle, repérer l'envie déguisée en conseil, poser des limites saines",
    ),
    (
        "Décisions sous pression & sang-froid",
        "biais des coûts irrécupérables, paralysie du choix, garder la maîtrise face à la provocation",
    ),
    (
        "Approfondissement / Niveau 2 inédit",
        "compléter un thème populaire sous un angle opposé ou l'erreur cachée que font ceux qui l'appliquent mal — avec une mécanique 100 % nouvelle",
    ),
)

VISUAL_WORLDS: tuple[dict[str, str], ...] = (
    {
        "name": "Café urbain sous la pluie",
        "lighting": "warm amber café lights, rainy window reflections",
        "stock_examples": "coffee shop conversation, rain window city, person thinking cafe, urban crosswalk rain",
        "avoid": "dark suit, chess board, luxury sports car",
    },
    {
        "name": "Architecture vitrée & lumière dorée",
        "lighting": "crisp golden hour sunlight, modern glass architecture",
        "stock_examples": "sunlight modern office, person walking golden hour, glass building reflection, confident walk daylight",
        "avoid": "dark alley, neon rain, chess board",
    },
    {
        "name": "Nuit néon & métropole",
        "lighting": "electric cyan and amber neon night reflections",
        "stock_examples": "neon street night walk, subway train window night, city night bokeh, night rain street",
        "avoid": "office desk, sunny beach, dark suit",
    },
    {
        "name": "Bureau cinéma & bibliothèque",
        "lighting": "warm desk lamp chiaroscuro, wood and books",
        "stock_examples": "library reading moody, writing notebook lamp, antique clock closeup, thoughtful portrait warm light",
        "avoid": "neon street, crowded mall, luxury car",
    },
    {
        "name": "Côte brumeuse & grands espaces",
        "lighting": "misty slate-blue coastal daylight, cinematic wind",
        "stock_examples": "ocean waves mist, person looking horizon, misty forest path, wind hair dramatic sky",
        "avoid": "boardroom, neon street, dark suit",
    },
    {
        "name": "Salle de réunion & foule dynamique",
        "lighting": "cool contemporary corporate cinema, sharp depth of field",
        "stock_examples": "business meeting tension, crowded street timelapse, handshake office daylight, elevator mirror reflection",
        "avoid": "beach sunset, antique library, neon rain",
    },
    {
        "name": "Appartement clair-obscur & fenêtre",
        "lighting": "sunbeams through window blinds, intimate 35mm realism",
        "stock_examples": "window shadow portrait, morning light apartment, mirror reflection thinking, hands holding cup",
        "avoid": "luxury car, chess board, crowded subway",
    },
    {
        "name": "Train & voyage nocturne",
        "lighting": "moving train lights, airport corridor motion",
        "stock_examples": "train window night lights, airport terminal walking, highway sunset drive, silhouette station platform",
        "avoid": "library books, coffee cup, dark suit",
    },
)


def pick_psychology_subtheme(history: Sequence[dict[str, Any]] | None) -> tuple[str, str]:
    """Deterministically rotate through the 12 complementary Psychology sub-themes."""
    idx = len(history or []) % len(PSYCHOLOGY_SUBTHEMES)
    return PSYCHOLOGY_SUBTHEMES[idx]


def pick_visual_world(history: Sequence[dict[str, Any]] | None) -> dict[str, str]:
    """Deterministically rotate through the 8 distinct live-action cinematic visual worlds."""
    idx = len(history or []) % len(VISUAL_WORLDS)
    return VISUAL_WORLDS[idx]

