# Velox — Pipeline TikTok Faceless Automatisé (GitHub Actions)

Pipeline 100 % autonome, résilient et prêt pour la production sur **GitHub Actions** pour la chaîne TikTok **« Velox »** : micro-histoires humaines & vérités de vie (ruptures, solitude, déception, force mentale, guérison) avec **acteurs réels (Coverr HD)** et **personnages récurrents (`character_bible`)**, voix off intime **RemyMultilingualNeural**, piano cinématique mélancolique, sous-titres **Montserrat-Black**, auto-optimisation sur vraies stats TikTok, **Story Quiz téléchargeable en HD en 1 clic** et publication automatique **TikTok Content Posting API v2**.

## Architecture

| Étape | Technologie | Détails |
| --- | --- | --- |
| Sourcing & Viral Lab | `src/format_lab.py` + YouTube Data API v3 + Gemini | **Mode `EXPLORE` (< 1 000 vues) :** rotation automatique sur **7 formats viraux** (*Fruits Parlants 3D, Anime, Fable 3D Pixar, Thriller Partie 1, Quiz 5s, Simulation 3D POV, Acteurs Réels*). **Mode `LOCK-IN` (≥ 1 000 vues) :** verrouille automatiquement le format gagnant (80 %) + alertes **ntfy** à 500 et 1 000 vues |
| Micro-histoires & personnages | `gemini-3.5-flash-lite` | `character_bible` récurrent, accroche brute 0–2 s, tournant émotionnel, déclencheur enregistrement/commentaire, requêtes acteurs réels EN, carte `story_quiz` |
| Voix off intime & synchro | `edge-tts` (`fr-FR-RemyMultilingualNeural` / fallback `Henri` & `Vivienne`) | Débit posé (`-2%`, pitch `-3Hz`), ajustement doux `[-10%, +10%]`, capture native `WordBoundary` |
| Visuels cinéma & acteurs | Hybride **Coverr / Pixabay / Pexels HD Video** + fallback **Pollinations AI** (`flux`, `1080×2120`) | Plans d'acteurs réels filmés (Coverr HD) + fallback IA cinéma cohérent avec `character_bible` |
| Sound design & montage | `sound_designer.py` (100 % gratuit) + FFmpeg + `Montserrat-Black.ttf` | **Piano feutré mélancolique + nappe de cordes douce**, transitions air discrètes, badge `HISTOIRE VELOX #N`, barre dorée, `-14 LUFS` |
| Story Quiz HD & notifs | `ntfy.sh` + GitHub Pages (`docs/story.html`) | Caption propre prête à copier + carte `SONDAGE VELOX` avec bouton **`Telecharger HD`** direct galerie + bilan quotidien du soir |
| Contrôle Qualité | `ffprobe` | Vérifie `1080×1920`, `h264`, `aac`, piste audio valide et durée cible (`32–48 s` court / `60,5–72 s` long) |
| Publication TikTok v2 | Content Posting API v2 + Display API | Refresh OAuth auto + sauvegarde GitHub Secrets, Direct Post/Inbox fallback, lecture réelle des stats (`user.info.stats`, `video.list`) |
| Résilience | `src/http_retry.py` | Backoff exponentiel + jitter sur 429/5xx/timeouts pour toutes les API externes |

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
