"""Main orchestrator for Velox — Automated Faceless TikTok Video Pipeline."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from src.analytics_engine import (
    build_optimization_brief,
    detect_new_milestone_alert,
    format_daily_digest,
    save_analytics,
    sync_tiktok_analytics,
)
from src.character_animator import animate_scene_assets
from src.config import (
    ANALYTICS_FILE,
    CHANNEL_NAME,
    DURATION_PROFILES,
    ENABLE_CHARACTER_ANIMATION,
    GEMINI_API_KEY,
    HF_MAX_ANIMATED_SCENES,
    HF_TOKEN,
    HISTORY_FILE,
    LAB_FORMAT,
    OUTPUT_DIR,
    PENDING_STORY_FILE,
    SERIES_STATE_FILE,
    STORIES_DIR,
    TAIL_PAD_SEC,
    TARGET_MIN_DURATION_SEC,
    TIKTOK_PRIVACY_LEVEL,
    VIDEO_COUNT,
    VIDEO_FORMAT,
    WORK_DIR,
    resolve_video_format,
)
from src.dilemma_engine import build_dilemma_video, generate_dilemma_script
from src.format_lab import (
    FormatSpec,
    choose_format_for_run,
    load_series_state,
    pick_visual_world,
    record_series_episode,
)
from src.notifier import (
    send_analytics_digest,
    send_breakout_alert,
    send_caption_notification,
    send_story_image_notification,
)
from src.publisher import publish_video
from src.qa_checker import check_video
from src.scriptwriter import expand_script_for_duration, generate_script, trim_script_for_duration
from src.sms_engine import build_sms_video, generate_sms_script
from src.subtitle_engine import generate_ass_subtitles
from src.topic_selector import Topic, load_history, record_topic, select_topics
from src.tts_engine import (
    allocate_scene_durations,
    synthesize_dialogue_voiceover,
    synthesize_voiceover,
)
from src.video_editor import build_video
from src.visual_engine import generate_cover, generate_scene_images, generate_story_card

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("velox")


def _check_prerequisites() -> None:
    if not GEMINI_API_KEY:
        raise RuntimeError(
            "Le secret GEMINI_API_KEY est manquant. Configure-le dans GitHub → Settings → Secrets and variables → Actions."
        )
    for binary in ("ffmpeg", "ffprobe"):
        if shutil.which(binary) is None:
            raise RuntimeError(
                f"Outil système requis introuvable : '{binary}'. Installe ffmpeg avant de lancer main.py."
            )


def _write_description_file(
    output_path: Path,
    topic: Topic,
    cover_title: str,
    description: str,
    hashtags: list[str],
    duration_sec: float,
    publish_note: str,
    format_name: str = "",
) -> Path:
    hashtags_line = " ".join(hashtags)
    fmt_line = f"FORMAT LAB : {format_name}\n" if format_name else ""
    content = (
        f"CHAÎNE : {CHANNEL_NAME}\n"
        f"{fmt_line}"
        f"CATÉGORIE : {topic.category}\n"
        f"TITRE : {topic.title}\n"
        f"TITRE COUVERTURE : {cover_title}\n"
        f"DURÉE : {duration_sec:.2f} s\n"
        f"SOURCE : {topic.source_url}\n"
        f"STATUT PUBLICATION : {publish_note}\n"
        f"\n"
        f"--- DESCRIPTION TIKTOK (À COPIER) ---\n"
        f"{description}\n\n"
        f"{hashtags_line}\n"
    )
    output_path.write_text(content, encoding="utf-8")
    return output_path


def _append_github_step_summary(
    video_idx: int,
    topic: Topic,
    cover_title: str,
    description: str,
    hashtags: list[str],
    duration_sec: float,
    publish_note: str,
    format_name: str = "",
) -> None:
    """Append a 1-click copyable TikTok caption & hashtags block to GitHub Actions Summary."""
    summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return

    hashtags_line = " ".join(hashtags)
    fmt_badge = f" · **Format :** {format_name}" if format_name else ""
    block = (
        f"### Vidéo #{video_idx} — {topic.title}\n\n"
        f"- **Catégorie :** {topic.category}{fmt_badge} · **Durée :** {duration_sec:.1f} s · **Couverture :** `{cover_title}`\n"
        f"- **Statut :** {publish_note}\n\n"
        f"**Description + hashtags (prêt à copier) :**\n\n"
        f"```text\n"
        f"{description.strip()}\n\n"
        f"{hashtags_line}\n"
        f"```\n\n---\n\n"
    )
    try:
        with Path(summary_path).open("a", encoding="utf-8") as fh:
            fh.write(block)
        logger.info("Résumé copiable ajouté à GITHUB_STEP_SUMMARY.")
    except OSError as exc:
        logger.warning("Impossible d'écrire dans GITHUB_STEP_SUMMARY : %s", exc)


def _pick_image_background(scene_assets: list[Path]) -> Path:
    """Return the first still image asset for cover/story backgrounds, or the first asset as fallback."""
    for path in scene_assets:
        if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and path.exists():
            return path
    return scene_assets[0]


def _publish_story_to_docs(story_path: Path, max_keep: int = 12) -> str:
    """Copy Story JPEG into docs/stories for permanent 1-tap HD download and prune oldest cards."""
    STORIES_DIR.mkdir(parents=True, exist_ok=True)
    dest = STORIES_DIR / story_path.name
    shutil.copy2(story_path, dest)

    existing = sorted(
        (p for p in STORIES_DIR.glob("*.jpg") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old_file in existing[max_keep:]:
        try:
            old_file.unlink()
        except OSError:
            pass
    return dest.name


def _queue_pending_story_push(
    filename: str,
    cover_title: str,
    story_question: str,
    queue_path: Path = PENDING_STORY_FILE,
) -> None:
    """Queue a Story push to be sent after GitHub Actions commits & pushes docs/stories."""
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, str]] = []
    if queue_path.exists():
        try:
            raw = json.loads(queue_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                items = [x for x in raw if isinstance(x, dict)]
        except (json.JSONDecodeError, OSError):
            items = []
    items.append(
        {
            "filename": filename,
            "cover_title": cover_title,
            "story_question": story_question,
        }
    )
    queue_path.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _produce_single_video(
    topic: Topic,
    video_idx: int,
    date_tag: str,
    history: list[dict],
    skip_publish: bool,
    privacy_level: str,
    video_format: str = "long",
    optimization_block: str = "",
    format_spec: FormatSpec | None = None,
) -> tuple[bool, Path | None, str]:
    profile = DURATION_PROFILES.get(video_format, DURATION_PROFILES["long"])
    prefix = f"velox_{date_tag}_{video_idx:02d}_{topic.slug[:40]}"
    job_work_dir = WORK_DIR / prefix
    job_work_dir.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    format_label = format_spec.name if format_spec else str(profile["label"])
    renderer = getattr(format_spec, "renderer", "standard") if format_spec is not None else "standard"
    is_multi_voice = bool(format_spec is not None and getattr(format_spec, "multi_voice", False))
    is_series_episode = is_multi_voice and renderer == "standard"
    series_context = ""
    series_episode_num: int | None = None
    series_badge_override = ""

    if is_series_episode:
        series_state = load_series_state(SERIES_STATE_FILE)
        series_title = str(series_state.get("series_title", "VELOXIA")).strip().upper() or "VELOXIA"
        series_episode_num = int(series_state.get("next_episode", 1))
        series_badge_override = f"{series_title} EPISODE {series_episode_num}"
        chars = series_state.get("characters", {}) if isinstance(series_state.get("characters"), dict) else {}
        char_lines = [
            f"- `{role}` ({info.get('name', role)}) : {info.get('visual', '')}"
            for role, info in chars.items()
            if isinstance(info, dict)
        ]
        prev_eps = series_state.get("episodes", []) if isinstance(series_state.get("episodes"), list) else []
        prev_block = ""
        if prev_eps:
            last_ep = prev_eps[-1]
            prev_block = (
                f"\nÉPISODE PRÉCÉDENT (#{last_ep.get('episode', series_episode_num - 1)} — {last_ep.get('title', '')}) :\n"
                f"Résumé : {last_ep.get('summary', '')}\n"
                f"Cliffhanger à reprendre : {last_ep.get('cliffhanger', '')}\n"
            )
        series_context = (
            f"SÉRIE EN COURS : {series_title} — ÉPISODE {series_episode_num}\n"
            f"UNIVERS : {series_state.get('premise', '')}\n"
            f"PERSONNAGES FIXES (réutilise ces descriptions anglaises EXACTES dans les `visual_prompt`) :\n"
            + "\n".join(char_lines)
            + prev_block
        )

    logger.info("=" * 72)
    logger.info(
        "PRODUCTION %s #%d [%s | %s] : %s",
        CHANNEL_NAME.upper(),
        video_idx,
        topic.category,
        format_label,
        topic.title,
    )
    logger.info("Source : %s", topic.source_url)
    logger.info("=" * 72)

    mp4_path = OUTPUT_DIR / f"{prefix}.mp4"
    cover_path = OUTPUT_DIR / f"{prefix}_cover.png"
    story_path = OUTPUT_DIR / f"{prefix}_story.jpg"
    episode_recap = ""
    cliffhanger = ""

    if renderer in ("sms", "dilemma"):
        if renderer == "sms":
            native_script = generate_sms_script(
                topic,
                history=history,
                optimization_block=optimization_block,
            )
            mp4_path, audio_duration, bg_img = build_sms_video(
                native_script,
                mp4_path,
                job_work_dir / "sms",
            )
        else:
            native_script = generate_dilemma_script(
                topic,
                history=history,
                optimization_block=optimization_block,
            )
            mp4_path, audio_duration, bg_img = build_dilemma_video(
                native_script,
                mp4_path,
                job_work_dir / "dilemma",
            )

        cover_title = native_script.cover_title
        cover_subtitle = native_script.cover_subtitle
        tiktok_description = native_script.tiktok_description
        hashtags = list(native_script.hashtags)
        story_question = native_script.story_question
        story_option_a = native_script.story_option_a
        story_option_b = native_script.story_option_b

        generate_cover(
            background_image_path=bg_img,
            cover_title=cover_title,
            cover_subtitle=cover_subtitle,
            output_path=cover_path,
        )
        try:
            generate_story_card(
                background_image_path=bg_img,
                category=topic.category,
                cover_title=cover_title,
                story_question=story_question,
                option_a=story_option_a,
                option_b=story_option_b,
                output_path=story_path,
            )
        except Exception as exc:
            logger.warning("Impossible de générer la carte Story (%s).", type(exc).__name__)
    else:
        visual_world: dict[str, str] | None = None
        if format_spec is not None and format_spec.id == "dark_psychology_fast":
            visual_world = pick_visual_world(history)
            logger.info("Univers visuel unique : %s", visual_world["name"])

        recent_lines = []
        for entry in history[-8:]:
            if isinstance(entry, dict) and entry.get("title"):
                t_s = str(entry.get("title", "")).strip()
                a_s = str(entry.get("angle", "") or "").strip()
                recent_lines.append(f"- {t_s}" + (f" ({a_s})" if a_s else ""))
        recent_topics_block = (
            "ANTI-REDONDANCE ÉDITORIALE (ne recycle JAMAIS ces conseils ou chutes récentes) :\n"
            + "\n".join(recent_lines)
            if recent_lines
            else ""
        )

        # 1. Scriptwriting (gemini-3.5-flash-lite, calibrated to active Viral Lab format)
        script = generate_script(
            topic,
            video_format=video_format,
            optimization_block=optimization_block,
            format_spec=format_spec,
            series_context=series_context,
            visual_world=visual_world,
            recent_topics_block=recent_topics_block,
        )

        # 2. Expressive French TTS matching the active Viral Lab format (or multi-voice dialogue!)
        audio_path = job_work_dir / "narration.mp3"
        tts_min = float(profile["tts_min_pacing_sec"])
        tts_max = float(profile["tts_max_pacing_sec"])
        tts_target = float(profile["tts_target_sec"])
        tts_kwargs: dict[str, object] = {
            "min_pacing_sec": tts_min,
            "max_pacing_sec": tts_max,
            "target_pacing_sec": tts_target,
        }
        if format_spec is not None:
            tts_kwargs["voice"] = format_spec.tts_voice
            tts_kwargs["rate"] = format_spec.tts_rate
            tts_kwargs["pitch"] = format_spec.tts_pitch

        exact_scene_durations: list[float] | None = None
        dialogue_line_paths: list[Path] | None = None
        if is_multi_voice:
            audio_duration, word_timings, exact_scene_durations, dialogue_line_paths = synthesize_dialogue_voiceover(
                script.scenes,
                audio_path,
                job_work_dir / "dialogue",
            )
        else:
            audio_duration, word_timings = synthesize_voiceover(
                script.full_narration,
                audio_path,
                **tts_kwargs,  # type: ignore[arg-type]
            )

        # Keep strictly inside the active format window
        if audio_duration < float(profile["expand_trigger_sec"]):
            expanded_script = expand_script_for_duration(
                script,
                audio_duration,
                video_format=video_format,
                optimization_block=optimization_block,
                format_spec=format_spec,
                series_context=series_context,
                visual_world=visual_world,
                recent_topics_block=recent_topics_block,
            )
            expanded_audio_path = job_work_dir / "narration_expanded.mp3"
            if is_multi_voice:
                exp_dur, exp_words, exp_scene_durs, exp_line_paths = synthesize_dialogue_voiceover(
                    expanded_script.scenes,
                    expanded_audio_path,
                    job_work_dir / "dialogue_expanded",
                )
            else:
                exp_dur, exp_words = synthesize_voiceover(
                    expanded_script.full_narration,
                    expanded_audio_path,
                    **tts_kwargs,  # type: ignore[arg-type]
                )
                exp_scene_durs, exp_line_paths = None, None
            if exp_dur > audio_duration:
                script = expanded_script
                audio_duration = exp_dur
                word_timings = exp_words
                exact_scene_durations = exp_scene_durs
                dialogue_line_paths = exp_line_paths
                shutil.move(str(expanded_audio_path), str(audio_path))
            else:
                logger.warning(
                    "Extension ignorée (%.2fs <= %.2fs original) : conservation du script initial plus long.",
                    exp_dur,
                    audio_duration,
                )
        elif audio_duration > float(profile["trim_trigger_sec"]):
            trimmed_script = trim_script_for_duration(
                script,
                audio_duration,
                video_format=video_format,
                optimization_block=optimization_block,
                format_spec=format_spec,
                series_context=series_context,
                visual_world=visual_world,
                recent_topics_block=recent_topics_block,
            )
            trimmed_audio_path = job_work_dir / "narration_trimmed.mp3"
            if is_multi_voice:
                trim_dur, trim_words, trim_scene_durs, trim_line_paths = synthesize_dialogue_voiceover(
                    trimmed_script.scenes,
                    trimmed_audio_path,
                    job_work_dir / "dialogue_trimmed",
                )
            else:
                trim_dur, trim_words = synthesize_voiceover(
                    trimmed_script.full_narration,
                    trimmed_audio_path,
                    **tts_kwargs,  # type: ignore[arg-type]
                )
                trim_scene_durs, trim_line_paths = None, None
            if trim_dur < audio_duration:
                script = trimmed_script
                audio_duration = trim_dur
                word_timings = trim_words
                exact_scene_durations = trim_scene_durs
                dialogue_line_paths = trim_line_paths
                shutil.move(str(trimmed_audio_path), str(audio_path))
            else:
                logger.warning(
                    "Réduction ignorée (%.2fs >= %.2fs original) : conservation du script initial plus court.",
                    trim_dur,
                    audio_duration,
                )

        tail_pad_sec = TAIL_PAD_SEC
        target_min_sec = float(profile["target_min_duration_sec"])
        if audio_duration + tail_pad_sec < target_min_sec:
            tail_pad_sec = min(4.0, round(target_min_sec - audio_duration + 0.2, 2))
            logger.info(
                "Outro musical ajusté (+%.2fs) pour garantir une durée >= %.1fs (%s).",
                tail_pad_sec,
                target_min_sec,
                video_format,
            )

        # 3. Visuals matching format (Coverr HD for live-action vs stylized 3D/Anime AI PNGs) + cover + Story Quiz
        scenes_dir = job_work_dir / "scenes"
        prefer_stock = format_spec.prefer_stock_video if format_spec is not None else True
        scene_images = generate_scene_images(script.scenes, topic, scenes_dir, prefer_stock_video=prefer_stock)
        bg_img = _pick_image_background(scene_images)
        generate_cover(
            background_image_path=bg_img,
            cover_title=script.cover_title,
            cover_subtitle=script.cover_subtitle,
            output_path=cover_path,
        )
        try:
            generate_story_card(
                background_image_path=bg_img,
                category=topic.category,
                cover_title=script.cover_title,
                story_question=script.story_question,
                option_a=script.story_option_a,
                option_b=script.story_option_b,
                output_path=story_path,
            )
        except Exception as exc:
            logger.warning("Impossible de générer la carte Story (%s).", type(exc).__name__)

        scene_durations = (
            exact_scene_durations
            if exact_scene_durations is not None and len(exact_scene_durations) == len(scene_images)
            else allocate_scene_durations(script.scenes, audio_duration)
        )

        # 3b. Free Hugging Face ZeroGPU talking-character animation / lip-sync (falls back to clean PNGs)
        if (
            ENABLE_CHARACTER_ANIMATION
            and format_spec is not None
            and getattr(format_spec, "animate_characters", False)
        ):
            scene_images = animate_scene_assets(
                scene_assets=scene_images,
                scenes=script.scenes,
                scene_durations=scene_durations,
                work_dir=job_work_dir / "animated_scenes",
                dialogue_audio_paths=dialogue_line_paths,
                hf_token=HF_TOKEN,
                max_animated_scenes=HF_MAX_ANIMATED_SCENES,
            )

        # 4. Dynamic Montserrat-Black ASS subtitles + format badge & signature accent color
        ass_path = job_work_dir / "subtitles.ass"
        episode_number = len(history) + 1
        sub_kwargs: dict[str, object] = {
            "cover_title": script.cover_title,
            "episode_number": episode_number,
            "total_duration": audio_duration + tail_pad_sec,
        }
        if format_spec is not None:
            sub_kwargs["badge_prefix"] = series_badge_override or format_spec.badge_prefix
            sub_kwargs["accent_color_bgr"] = format_spec.subtitle_accent_bgr
        generate_ass_subtitles(word_timings, ass_path, **sub_kwargs)  # type: ignore[arg-type]

        # 5. FFmpeg assembly with exact speaker-aligned durations & format-matched BGM mood
        bgm_mood = format_spec.bgm_mood if format_spec is not None else "emotional_piano"
        build_video(
            scene_images=scene_images,
            scene_base_durations=scene_durations,
            audio_path=audio_path,
            ass_path=ass_path,
            output_mp4_path=mp4_path,
            work_dir=job_work_dir / "render",
            transition_sec=0.04 if is_multi_voice else (0.12 if video_format == "short" else 0.22),
            tail_pad_sec=tail_pad_sec,
            bgm_mood=bgm_mood,
        )

        cover_title = script.cover_title
        cover_subtitle = script.cover_subtitle
        tiktok_description = script.tiktok_description
        hashtags = list(script.hashtags)
        story_question = script.story_question
        episode_recap = script.episode_recap
        cliffhanger = script.cliffhanger

    # 6. QA validation via ffprobe (fast punchy 15-34s window for native SMS & Dilemma formats)
    if renderer in ("sms", "dilemma"):
        qa_min_dur, qa_max_dur, qa_soft_max = 15.0, 34.0, 28.0
    else:
        qa_min_dur = float(profile["min_duration_sec"])
        qa_max_dur = float(profile["max_duration_sec"])
        qa_soft_max = float(profile["soft_max_warn_sec"])
    qa = check_video(
        mp4_path,
        min_duration_sec=qa_min_dur,
        max_duration_sec=qa_max_dur,
        soft_max_warn_sec=qa_soft_max,
    )
    desc_path = OUTPUT_DIR / f"{prefix}_description.txt"
    if not qa.passed:
        _write_description_file(
            desc_path,
            topic,
            cover_title,
            tiktok_description,
            hashtags,
            audio_duration,
            f"QA ÉCHOUÉ : {'; '.join(qa.errors)}",
            format_name=format_label,
        )
        return False, mp4_path, f"QA échoué : {'; '.join(qa.errors)}"

    # Persist topic + format_id (+ series episode continuity!) only after passing QA
    record_topic(
        topic,
        history=history,
        history_path=HISTORY_FILE,
        format_id=format_spec.id if format_spec is not None else "",
    )
    if is_series_episode and series_episode_num is not None:
        record_series_episode(
            episode_num=series_episode_num,
            title=topic.title,
            summary=episode_recap or cover_subtitle,
            cliffhanger=cliffhanger or tiktok_description,
            path=SERIES_STATE_FILE,
        )
        logger.info("Continuité série VELOXIA enregistrée : Épisode %d → prochain #%d.", series_episode_num, series_episode_num + 1)

    # 7. TikTok Content Posting API v2 (OAuth refresh -> Direct Post -> Inbox Draft fallback)
    caption = f"{tiktok_description}\n{' '.join(hashtags)}".strip()
    if skip_publish:
        pub_status = "Publication ignorée (--skip-publish)"
        logger.info(pub_status)
    else:
        pub_res = publish_video(mp4_path, caption=caption, privacy_level=privacy_level)
        if pub_res.published:
            pub_status = f"Publié [{pub_res.mode}] publish_id={pub_res.publish_id} ({pub_res.status})"
        elif pub_res.skipped:
            pub_status = "Non publié (tokens TikTok absents — prêt dans Artifacts)"
        else:
            pub_status = f"Échec publication : {pub_res.message}"

    _write_description_file(
        desc_path,
        topic,
        cover_title,
        tiktok_description,
        hashtags,
        qa.duration,
        pub_status,
        format_name=format_label,
    )
    _append_github_step_summary(
        video_idx=video_idx,
        topic=topic,
        cover_title=cover_title,
        description=tiktok_description,
        hashtags=hashtags,
        duration_sec=qa.duration,
        publish_note=pub_status,
        format_name=format_label,
    )
    send_caption_notification(
        title=topic.title,
        cover_title=cover_title,
        description=tiktok_description,
        hashtags=hashtags,
        duration_sec=qa.duration,
        publish_note=pub_status,
    )
    if story_path.exists():
        try:
            published_name = _publish_story_to_docs(story_path)
            if os.getenv("GITHUB_ACTIONS", "").lower() == "true":
                _queue_pending_story_push(published_name, cover_title, story_question)
                logger.info("Carte Story préparée pour push ntfy HD après git push : %s", published_name)
            else:
                send_story_image_notification(
                    image_path=story_path,
                    cover_title=cover_title,
                    story_question=story_question,
                )
        except Exception as exc:
            logger.warning("Erreur préparation notification Story (%s).", type(exc).__name__)

    return True, mp4_path, f"{qa.duration:.1f}s | {qa.width}x{qa.height} | {qa.file_size_mb:.2f} Mo | {format_label} | {pub_status}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"{CHANNEL_NAME} — Pipeline TikTok automatisé")
    parser.add_argument(
        "--count",
        type=int,
        default=VIDEO_COUNT,
        help="Nombre de vidéos à générer (défaut : 1).",
    )
    parser.add_argument(
        "--format",
        type=str,
        choices=("auto", "short", "long"),
        default=VIDEO_FORMAT if VIDEO_FORMAT in ("auto", "short", "long") else "auto",
        help="Format durée (auto = court en exploration, puis mix 2 courtes + 1 longue).",
    )
    parser.add_argument(
        "--lab-format",
        type=str,
        default=LAB_FORMAT,
        help="Format créatif Viral Lab (auto ou id précis : talking_fruits_3d, anime_story, etc.).",
    )
    parser.add_argument(
        "--skip-publish",
        action="store_true",
        help="Désactive la publication TikTok (génère uniquement les Artifacts).",
    )
    parser.add_argument(
        "--privacy-level",
        type=str,
        default=TIKTOK_PRIVACY_LEVEL,
        help="Niveau de confidentialité Direct Post TikTok (ex: SELF_ONLY, PUBLIC_TO_EVERYONE).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    target_count = max(1, args.count)
    privacy_level = (args.privacy_level or "SELF_ONLY").strip().upper()
    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")

    _check_prerequisites()

    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR, ignore_errors=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if PENDING_STORY_FILE.exists():
        PENDING_STORY_FILE.unlink(missing_ok=True)

    # 0. TikTok Display API analytics sync, breakout alerts & Viral Lab format selection
    analytics_data = sync_tiktok_analytics(ANALYTICS_FILE, HISTORY_FILE)
    milestone = detect_new_milestone_alert(analytics_data)
    if milestone is not None:
        m_key, m_title, m_body = milestone
        if send_breakout_alert(m_title, m_body):
            analytics_data.setdefault("alerted_milestones", []).append(m_key)
            save_analytics(analytics_data, ANALYTICS_FILE)

    history = load_history(HISTORY_FILE)
    format_spec, lab_state = choose_format_for_run(
        analytics_data,
        history,
        forced_format=args.lab_format,
    )
    logger.info(
        "VIRAL LAB [%s] → Format sélectionné : %s (%s) | %s",
        lab_state["mode"].upper(),
        format_spec.name,
        format_spec.id,
        lab_state["reason"],
    )

    # In explore mode with auto duration, stay on punchy short format until a format hits 1 000 views
    if args.format == "auto" and lab_state["mode"] == "explore":
        active_format = "short"
    else:
        active_format = resolve_video_format(args.format)
    profile = DURATION_PROFILES[active_format]

    logger.info(
        "Démarrage %s — %d vidéo(s) | lab=%s | durée=%s (%s) | privacy=%s | date=%s",
        CHANNEL_NAME,
        target_count,
        format_spec.id,
        active_format,
        profile["label"],
        privacy_level,
        date_tag,
    )

    opt_brief = build_optimization_brief(ANALYTICS_FILE)
    if opt_brief.get("has_data"):
        logger.info("Auto-optimisation Velox active : %s", opt_brief.get("summary_line", ""))

    # Topic sourcing tailored to the selected Viral Lab format + deduplication
    topics = select_topics(
        count=target_count,
        history_path=HISTORY_FILE,
        optimization_brief=opt_brief,
        format_spec=format_spec,
    )

    summary: list[tuple[int, str, bool, str]] = []
    successes = 0
    for idx, topic in enumerate(topics, start=1):
        try:
            ok, _mp4_path, note = _produce_single_video(
                topic=topic,
                video_idx=idx,
                date_tag=date_tag,
                history=history,
                skip_publish=args.skip_publish,
                privacy_level=privacy_level,
                video_format=active_format,
                optimization_block=str(opt_brief.get("prompt_block", "") or ""),
                format_spec=format_spec,
            )
            summary.append((idx, topic.title, ok, note))
            if ok:
                successes += 1
        except Exception as exc:
            logger.exception("Erreur production vidéo %d (%s) : %s", idx, topic.title, exc)
            summary.append((idx, topic.title, False, str(exc)))

    # Optional 1x/day evening stats digest via ntfy
    utc_hour = datetime.now(timezone.utc).hour
    if 18 <= utc_hour <= 23 and analytics_data.get("last_digest_date") != date_tag:
        digest = format_daily_digest(analytics_data)
        if digest is not None and send_analytics_digest(*digest):
            analytics_data["last_digest_date"] = date_tag
            save_analytics(analytics_data, ANALYTICS_FILE)

    logger.info("=" * 72)
    logger.info("RÉSUMÉ FINAL %s : %d/%d vidéo(s) validée(s)", CHANNEL_NAME.upper(), successes, target_count)
    for idx, title, ok, note in summary:
        badge = "OK" if ok else "ÉCHEC"
        logger.info("  [%s] Vidéo %d — %s (%s)", badge, idx, title, note)
    logger.info("Dossier Artifacts : %s", OUTPUT_DIR)
    logger.info("=" * 72)

    return 0 if successes == target_count else 1


if __name__ == "__main__":
    sys.exit(main())
