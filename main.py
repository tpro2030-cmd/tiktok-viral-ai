"""Main orchestrator for TikTok Viral AI — GitHub Actions Edition."""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from src.config import GEMINI_API_KEY, HISTORY_FILE, OUTPUT_DIR, VIDEO_COUNT, WORK_DIR
from src.publisher import publish_video
from src.qa_checker import check_video
from src.scriptwriter import expand_script_for_duration, generate_script
from src.subtitle_engine import generate_ass_subtitles
from src.topic_selector import Topic, load_history, record_topic, select_topics
from src.tts_engine import allocate_scene_durations, synthesize_voiceover
from src.video_editor import build_video
from src.visual_engine import generate_cover, generate_scene_images

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("main")


def _check_prerequisites() -> None:
    if not GEMINI_API_KEY:
        raise RuntimeError(
            "Le secret GEMINI_API_KEY est manquant. Ajoute-le dans GitHub → Settings → Secrets and variables → Actions."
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
) -> Path:
    hashtags_line = " ".join(hashtags)
    content = (
        f"TITRE : {topic.title}\n"
        f"TITRE COUVERTURE : {cover_title}\n"
        f"DURÉE : {duration_sec:.2f} s\n"
        f"SOURCE WIKIPEDIA : {topic.wikipedia_url}\n"
        f"\n"
        f"--- DESCRIPTION TIKTOK (À COPIER) ---\n"
        f"{description}\n\n"
        f"{hashtags_line}\n"
    )
    output_path.write_text(content, encoding="utf-8")
    return output_path


def _produce_single_video(
    topic: Topic,
    video_idx: int,
    date_tag: str,
    history: list[dict],
    skip_publish: bool,
) -> tuple[bool, Path | None, str]:
    prefix = f"{date_tag}_{video_idx:02d}_{topic.slug[:45]}"
    job_work_dir = WORK_DIR / prefix
    job_work_dir.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    logger.info("=" * 72)
    logger.info("PRODUCTION VIDÉO %d : %s", video_idx, topic.title)
    logger.info("Source Wikipedia : %s", topic.wikipedia_url)
    logger.info("=" * 72)

    # 2. Scriptwriting (gemini-3.5-flash-lite)
    script = generate_script(topic)

    # 3. French TTS voiceover (edge-tts)
    audio_path = job_work_dir / "narration.mp3"
    audio_duration = synthesize_voiceover(script.full_narration, audio_path)

    # Extra safety retry if still below 61.5s
    if audio_duration < 61.5:
        script = expand_script_for_duration(script, audio_duration)
        audio_duration = synthesize_voiceover(script.full_narration, audio_path, rate="+0%", min_duration_sec=0.0)

    # 4. 9:16 Visuals + Cover PNG
    scenes_dir = job_work_dir / "scenes"
    scene_images = generate_scene_images(script.scenes, topic, scenes_dir)
    cover_path = OUTPUT_DIR / f"{prefix}_cover.png"
    generate_cover(
        background_image_path=scene_images[0],
        cover_title=script.cover_title,
        cover_subtitle=script.cover_subtitle,
        output_path=cover_path,
    )

    # 5. Dynamic ASS subtitles (faster-whisper small int8 CPU)
    ass_path = job_work_dir / "subtitles.ass"
    generate_ass_subtitles(audio_path, ass_path)

    # 6. FFmpeg assembly (Ken Burns + xfade + ASS + -14 LUFS)
    scene_durations = allocate_scene_durations(script.scenes, audio_duration)
    mp4_path = OUTPUT_DIR / f"{prefix}.mp4"
    build_video(
        scene_images=scene_images,
        scene_base_durations=scene_durations,
        audio_path=audio_path,
        ass_path=ass_path,
        output_mp4_path=mp4_path,
        work_dir=job_work_dir / "render",
    )

    # 7. Write TikTok description + hashtags
    desc_path = OUTPUT_DIR / f"{prefix}_description.txt"
    _write_description_file(
        output_path=desc_path,
        topic=topic,
        cover_title=script.cover_title,
        description=script.tiktok_description,
        hashtags=script.hashtags,
        duration_sec=audio_duration,
    )

    # 8. QA check via ffprobe
    qa = check_video(mp4_path)
    if not qa.passed:
        return False, mp4_path, f"QA échoué : {'; '.join(qa.errors)}"

    # Persist topic to history.json only after passing QA
    record_topic(topic, history=history, history_path=HISTORY_FILE)

    # 9. Optional TikTok publication
    if skip_publish:
        pub_status = "Publication ignorée (--skip-publish)"
    else:
        pub_res = publish_video(mp4_path, title=script.cover_title)
        pub_status = "Publié TikTok Inbox" if pub_res.published else "Prêt dans Artifacts GitHub"

    return True, mp4_path, f"{qa.duration:.1f}s | {qa.width}x{qa.height} | {qa.file_size_mb:.2f} Mo | {pub_status}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TikTok Viral AI — Pipeline quotidien automatisé")
    parser.add_argument(
        "--count",
        type=int,
        default=VIDEO_COUNT,
        help="Nombre de vidéos à générer (défaut : 2).",
    )
    parser.add_argument(
        "--skip-publish",
        action="store_true",
        help="Désactive l'envoi vers l'API TikTok même si TIKTOK_ACCESS_TOKEN est défini.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    target_count = max(1, args.count)
    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")

    logger.info("Démarrage TikTok Viral AI — %d vidéo(s) cible(s) (%s)", target_count, date_tag)
    _check_prerequisites()

    # Clean work dir for fresh run while keeping output/ for artifact upload
    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR, ignore_errors=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Select & deduplicate verified historical topics
    topics = select_topics(count=target_count, history_path=HISTORY_FILE)
    history = load_history(HISTORY_FILE)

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
            )
            summary.append((idx, topic.title, ok, note))
            if ok:
                successes += 1
        except Exception as exc:
            logger.exception("Erreur lors de la production de la vidéo %d (%s) : %s", idx, topic.title, exc)
            summary.append((idx, topic.title, False, str(exc)))

    logger.info("=" * 72)
    logger.info("RÉSUMÉ FINAL : %d/%d vidéo(s) validée(s)", successes, target_count)
    for idx, title, ok, note in summary:
        badge = "OK" if ok else "ÉCHEC"
        logger.info("  [%s] Vidéo %d — %s (%s)", badge, idx, title, note)
    logger.info("Dossier Artifacts : %s", OUTPUT_DIR)
    logger.info("=" * 72)

    return 0 if successes == target_count else 1


if __name__ == "__main__":
    sys.exit(main())
