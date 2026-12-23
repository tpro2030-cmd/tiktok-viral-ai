# TikTok Viral AI — GitHub Actions Edition

Pipeline 100 % automatisé et **100 % gratuit** pour générer chaque jour **2 vidéos TikTok françaises (65 à 85 secondes)** dans la niche **« Histoire cachée & mystères vérifiés »**, directement sur **GitHub Actions** (aucune installation locale requise, sans Telegram).

## Stack 100 % gratuite

| Étape | Outil | Rôle |
| --- | --- | --- |
| Automatisation | GitHub Actions (`ubuntu-latest`) | Exécution quotidienne à 06h00 UTC + déclenchement manuel |
| Recherche & Script | Gemini (`gemini-3.5-flash-lite`) + Wikipedia REST API | Sélection de 2 faits vérifiés, déduplication & script FR 18–22 scènes |
| Découverte (optionnel) | YouTube Data API v3 | Scan des Shorts US récents de la niche Histoire si `YOUTUBE_API_KEY` est fourni |
| Voix off FR | `edge-tts` (`fr-FR-HenriNeural`, `+8%`) | Voix off masculine rythmée et naturelle en français |
| Visuels 9:16 | Pollinations.ai (`flux`, `enhance=true`) + fallback Wikimedia Commons | 18 à 22 plans photo-réalistes 1080×1920 (recadrés sans filigrane) + couverture `cover.png` (Pillow) |
| Sous-titres | `faster-whisper` (`small`, CPU `int8`) | Sous-titres `.ass` viraux (Montserrat Black 78, 2–3 mots max, mot actif jaune `#FFD700` avec effet pop) |
| Montage vidéo | FFmpeg (`libx264` + `libass`) | 1080×1920, 30 fps, Ken Burns haute résolution, vignettage cinéma `PI/4`, transitions `xfade`, audio normalisé `-14 LUFS` |
| Contrôle Qualité | `ffprobe` | Vérification résolution `1080×1920`, durée `>= 61s`, piste audio valide |
| Publication (optionnel) | TikTok Content Posting API | Envoi vers la boîte de réception TikTok si `TIKTOK_ACCESS_TOKEN` est défini |

## Structure du projet

```text
tiktok-viral-ai/
├── .github/
│   └── workflows/
│       └── daily_video.yml      # Workflow automatique (cron 06h00 UTC + manuel)
├── data/
│   └── history.json             # Historique des sujets traités (anti-doublon)
├── src/
│   ├── config.py                # Configuration centralisée et constantes
│   ├── topic_selector.py        # Sélection, YouTube Shorts (opt.), Wikipedia & déduplication
│   ├── scriptwriter.py          # Script FR 18–22 scènes via gemini-3.5-flash-lite
│   ├── tts_engine.py            # Synthèse vocale edge-tts (fr-FR-HenriNeural, +8%)
│   ├── visual_engine.py         # Images Pollinations Flux + recadrage anti-filigrane + Wikimedia + couverture PNG
│   ├── subtitle_engine.py       # Sous-titres dynamiques .ass Montserrat Black via faster-whisper
│   ├── video_editor.py          # Montage FFmpeg Ken Burns HD, vignette cinéma, xfade, .ass, -14 LUFS
│   ├── qa_checker.py            # Validation ffprobe (1080x1920, >= 61s, audio)
│   └── publisher.py             # Publication TikTok optionnelle
├── main.py                      # Orchestrateur principal
├── requirements.txt             # Dépendances Python
├── .gitignore
└── README_FR.md
```

## Déploiement sur GitHub en 5 minutes

### 1. Créer le dépôt GitHub
1. Crée un nouveau dépôt **privé ou public** sur GitHub.
2. Envoie tout le contenu de ce projet sur la branche `main`.

### 2. Ajouter les secrets GitHub Actions
Va dans **Settings → Secrets and variables → Actions → New repository secret** :

- **`GEMINI_API_KEY`** *(obligatoire)* : récupère une clé gratuite sur [Google AI Studio](https://aistudio.google.com/apikey).
- **`YOUTUBE_API_KEY`** *(optionnel)* : active le scan des Shorts US Histoire récents.
- **`TIKTOK_ACCESS_TOKEN`** *(optionnel)* : active l'envoi automatique vers la boîte de réception TikTok (sinon les vidéos restent prêtes dans les Artifacts GitHub).

### 3. Autoriser l'auto-commit de l'historique (`data/history.json`)
Va dans **Settings → Actions → General → Workflow permissions** :
1. Sélectionne **Read and write permissions**.
2. Clique sur **Save**.

> Cette étape permet au workflow de sauvegarder automatiquement `data/history.json` après chaque exécution afin de ne jamais refaire deux fois le même sujet.

### 4. Lancer le workflow
- **Automatique :** s'exécute chaque jour à **06h00 UTC** (`cron: '0 6 * * *'`).
- **Manuel :** va dans l'onglet **Actions → TikTok Viral AI — Daily Video Pipeline → Run workflow**. Tu peux même choisir le nombre de vidéos (par défaut `2`).

### 5. Récupérer tes vidéos générées
À la fin de l'exécution, ouvre le run dans l'onglet **Actions** puis descends jusqu'à la section **Artifacts**.
Télécharge l'archive `tiktok-videos-<numéro>` (conservée **14 jours**) contenant pour chaque vidéo :
- `*.mp4` : vidéo finale 1080×1920 prête à poster
- `*_cover.png` : couverture TikTok 1080×1920
- `*_description.txt` : titre, description TikTok, hashtags et source Wikipedia vérifiée

## Dépannage rapide

- **Le workflow échoue sur `GEMINI_API_KEY` manquant** : vérifie l'orthographe exacte du secret dans *Settings → Secrets and variables → Actions*.
- **L'auto-commit de `data/history.json` est refusé (403)** : vérifie que *Workflow permissions* est bien réglé sur *Read and write permissions*.
- **Pollinations.ai est lent ou indisponible** : le pipeline réessaie automatiquement 3 fois puis bascule vers Wikimedia Commons (avec étalonnage sombre cinématographique) afin d'éviter toute interruption.
