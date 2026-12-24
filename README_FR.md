# Velox — Pipeline TikTok Faceless Automatisé (GitHub Actions)

Pipeline 100 % autonome, résilient et prêt pour la production sur **GitHub Actions** pour la chaîne TikTok faceless **« Velox »** : sourcing viral mondial, script émotionnel de **61–65 s (monétisable TikTok Creator Rewards, ≥ 1 min)**, voix off expressive avec timestamps natifs, visuels sans filigrane (priorité **Coverr HD** avec bascule automatique sans arrêt vers le rendu boosté **Pollinations AI**), sous-titres viraux **Montserrat-Black** et publication automatique via **TikTok Content Posting API v2** (avec rafraîchissement OAuth automatique et fallback brouillon).

## Architecture

| Étape | Technologie | Détails |
| --- | --- | --- |
| Sourcing viral mondial | YouTube Data API v3 + Gemini | Détection des Shorts viraux mondiaux (faits insolites, tech, mystères, records, actus virales) triés par vues + déduplication `data/history.json` |
| Script émotionnel (61–65 s) | `gemini-3.5-flash-lite` | Hook choc dès les 2 premières secondes, ton oral humain, 14–16 scènes (165–180 mots), CTA subtil, prompts visuels EN, titre & hashtags optimisés |
| Voix off & synchronisation | `edge-tts` (`fr-FR-HenriNeural` / fallback `Denise` & `Remy`) | Débit ajusté dynamiquement vers `62,5 s`, pitch `+2Hz`, capture native `WordBoundary` pour sous-titres ultra-précis (sans Whisper) |
| Visuels animés & IA | Hybride **Coverr / Pixabay / Pexels HD Video** + fallback auto **Pollinations AI** (`flux`, `1080×2120`) + Wikipedia | Priorité aux vrais clips HD **Coverr** ; si quota/erreur (`401/402/403/429` ou erreurs consécutives), bascule automatique sans arrêt sur Pollinations AI + 6 mouvements caméra dynamiques + hook punch-in |
| Sound design & montage | `sound_designer.py` (100 % gratuit, zéro droits d'auteur) + FFmpeg + `Montserrat-Black.ttf` | Musique d'ambiance suspense, boom sub-bass à 0 s, whooshes sur chaque transition, impact milieu vidéo, **barre de rétention dorée animée**, Ken Burns, `xfade`, sous-titres `Montserrat-Black`, `-14 LUFS`, outro musical auto si besoin pour `≥ 61 s` |
| Contrôle Qualité | `ffprobe` | Vérifie `1080×1920`, `h264`, `aac`, piste audio valide et durée monétisable `≥ 60,5 s` (alerte douce > `65,5 s`, erreur > `72 s`) |
| Publication TikTok v2 | Content Posting API v2 | Refresh OAuth automatique (`/v2/oauth/token/`), Direct Post (`/v2/post/publish/video/init/`, `SELF_ONLY` par défaut en Sandbox), fallback automatique brouillon Inbox (`/v2/post/publish/inbox/video/init/`), suivi de statut |
| Résilience | `src/http_retry.py` | Backoff exponentiel + jitter sur 429/5xx/timeouts pour Gemini, YouTube, Pollinations, Wikimedia et TikTok |

## Structure du projet

```text
tiktok-viral-ai/
├── .github/
│   └── workflows/
│       └── daily_video.yml      # Cron toutes les 2h (0 */2 * * *) + workflow_dispatch
├── assets/
│   └── fonts/
│       └── Montserrat-Black.ttf # Police embarquée (utilisée via fontsdir)
├── data/
│   ├── history.json             # Historique anti-doublon (slug + youtube_video_id)
│   └── analytics.json           # Stats TikTok Display API & historique quotidien
├── src/
│   ├── config.py                # Configuration & secrets Velox
│   ├── http_retry.py            # Retry exponentiel centralisé (429/5xx/timeout)
│   ├── analytics_engine.py      # Synchro Display API + auto-optimisation Gemini + bilan soir
│   ├── topic_selector.py        # Sourcing YouTube viral mondial + déduplication
│   ├── scriptwriter.py          # Script émotionnel + Story Quiz (gemini-3.5-flash-lite)
│   ├── tts_engine.py            # edge-tts + timestamps WordBoundary natifs
│   ├── visual_engine.py         # Visuels 1080×2120 + couverture VELOX + carte Story Quiz
│   ├── subtitle_engine.py       # Sous-titres .ass Montserrat-Black jaune/blanc
│   ├── video_editor.py          # Crop FFmpeg 1080×1920, Ken Burns, xfade, ASS, -14 LUFS
│   ├── qa_checker.py            # Validation ffprobe (1080×1920, H.264/AAC)
│   ├── notifier.py              # Push téléphone ntfy (caption, carte Story, bilan stats)
│   └── publisher.py             # OAuth refresh + Direct Post + Inbox Draft fallback
├── main.py                      # Orchestrateur principal Velox
├── requirements.txt             # Dépendances légères (sans Whisper)
├── .gitignore
└── README_FR.md
```

## Secrets GitHub Actions configurés

Dans **Settings → Secrets and variables → Actions** :

| Secret | Rôle |
| --- | --- |
| `GEMINI_API_KEY` | Génération des scripts et sélection éditoriale (`gemini-3.5-flash-lite`) |
| `YOUTUBE_API_KEY` | Sourcing des tendances virales mondiales (YouTube Data API v3) |
| `COVERR_API_KEY` *(optionnel gratuit, sans blocage)* | Vrais clips vidéo HD sans filigrane ([coverr.co/developers](https://coverr.co/developers) — clé instantanée, 50 req/h, sans carte bancaire) |
| `PIXABAY_API_KEY` *(optionnel gratuit, alternatif)* | Vrais clips vidéo HD gratuits ([pixabay.com/api/docs](https://pixabay.com/api/docs/)) |
| `PEXELS_API_KEY` *(optionnel gratuit, alternatif)* | Alternative si tu possèdes déjà une clé Pexels (les nouvelles clés sont temporairement en pause) |
| `POLLINATIONS_API_KEY` *(optionnel)* | Génération d'images instantanée sans limite (sinon cadence auto gratuite : 1 image / 46 s + fallback Wikipedia EN/FR) |
| `TIKTOK_CLIENT_KEY` | OAuth v2 — identifiant de l'app TikTok |
| `TIKTOK_CLIENT_SECRET` | OAuth v2 — secret de l'app TikTok |
| `TIKTOK_ACCESS_TOKEN` | **User Access Token** OAuth (`act....`, sans `Bearer ` ni guillemets) |
| `TIKTOK_REFRESH_TOKEN` | **Refresh Token** OAuth (`rft....`) pour renouvellement automatique avant chaque upload |
| `GH_SECRETS_TOKEN` *(indispensable pour la rotation auto)* | Fine-grained PAT limité à `tiktok-viral-ai` avec **Secrets: Read and write** — sauvegarde automatiquement les nouveaux `TIKTOK_ACCESS_TOKEN` / `TIKTOK_REFRESH_TOKEN` après chaque rafraîchissement (fini les `invalid_grant` !) |
| `NTFY_TOPIC` *(optionnel gratuit, zéro compte)* | Nom de canal privé [ntfy.sh](https://ntfy.sh) pour recevoir instantanément sur Android/iOS la **description + les hashtags prêts à copier** à chaque vidéo générée |

### Tester tes tokens TikTok en 15 secondes
Va dans **Actions → Velox — Check TikTok OAuth Secrets → Run workflow** : ce diagnostic vérifie la présence/le format des secrets (sans jamais afficher leur valeur), teste `grant_type=refresh_token` et valide `/v2/user/info/` sans rien publier.

### Permissions requises
Dans **Settings → Actions → General → Workflow permissions**, vérifie que **Read and write permissions** est activé (auto-commit de `data/history.json`).

## Déclenchement & Passage Sandbox → Production

- **Automatique — Mix intelligent (3 vidéos / jour aux heures de pointe France) :**
  - `10h30 UTC` (~12h00 Paris) & `16h30 UTC` (~18h00 Paris) → **Format court `35–42 s`** *(forte complétion & croissance rapide vers 10 000 abonnés)*.
  - `19h00 UTC` (~20h30 Paris) → **Dossier complet `61–65 s`** *(format monétisable TikTok Creator Rewards)*.
  - Rotation sur **8 requêtes recentrées** (*Psychologie, Mystères, Histoire secrète, Faits cachés, Espace & Science*).
  - Variable optionnelle **`VIDEO_FORMAT`** : `auto` par défaut (mix 2 courtes + 1 longue) — passez-la à **`long`** en 1 clic dès les 10 000 abonnés atteints !
- **Conversion abonnés intégrée :** badge doré `DOSSIER VELOX #N` + titre choc sur la **frame 0** (miniatures lisibles sur la grille profil) + bandeau visuel `+ ABONNE-TOI • VELOX` dans les 5 dernières secondes.
- **Manuel :** onglet **Actions → Velox — Automated TikTok Video Pipeline → Run workflow**.
- **Mode Sandbox (par défaut) :** `TIKTOK_PRIVACY_LEVEL=SELF_ONLY` (obligatoire avant audit TikTok — activez *Compte privé* sur Velox si vous voulez du Direct Post privé, sinon les vidéos arrivent en brouillon Inbox).
- **Passage en Production (objectif 10 000 abonnés) :** dès que l'app est approuvée par TikTok, créez une **Variable** de dépôt (`Settings → Secrets and variables → Actions → Variables`) nommée `TIKTOK_PRIVACY_LEVEL` avec la valeur `PUBLIC_TO_EVERYONE` (et repassez le compte **Velox** en Public).
- **Fallback automatique :** si Direct Post (`video.publish`) est restreint ou échoue, la vidéo est automatiquement envoyée en **brouillon Inbox** (`video.upload`).
- **Artifacts :** chaque vidéo (`.mp4`), couverture (`.png`) et description (`.txt`) est sauvegardée **3 jours** dans les Artifacts GitHub.
