# TikTok Viral AI — GitHub Actions Edition

Pipeline 100 % automatisé et **100 % gratuit** pour générer chaque jour **2 vidéos TikTok françaises (65 à 85 secondes)** dans la niche **« Histoire cachée & mystères vérifiés »**, directement sur **GitHub Actions** (aucune installation locale requise, sans Telegram).

## Stack 100 % gratuite

| Étape | Outil | Rôle |
| --- | --- | --- |
| Automatisation | GitHub Actions (`ubuntu-latest`) | Exécution quotidienne à 06h00 UTC + déclenchement manuel |
| Recherche & Script | Gemini (`gemini-3.5-flash-lite`) + Wikipedia REST API | Sélection de 2 faits vérifiés, déduplication & script FR 18–22 scènes |
| Découverte (optionnel) | YouTube Data API v3 | Scan des Shorts US récents de la niche Histoire si `YOUTUBE_API_KEY` est fourni |
| Voix off FR | `edge-tts` (`fr-FR-RemyMultilingualNeural`, fallback `Vivienne`, `+4%`) | Voix off humaine et expressive en français (ton oral/émotionnel) |
| Visuels 9:16 | Pollinations.ai (`flux`, `1080×2120`, `enhance=true`) + fallback Wikimedia | 18 à 22 plans photo-réalistes recadrés de 200 px en bas (zéro zoom, zéro filigrane) + couverture `cover.png` |
| Sous-titres | `faster-whisper` (`small`, CPU `int8`) + `Montserrat-Black.ttf` embarquée | 1–2 mots max centrés (`Alignment=5`), taille `92`, `Outline=8`, `Shadow=5`, alternance jaune/cyan avec pop |
| Montage vidéo | FFmpeg (`libx264` + `libass` avec `fontsdir=assets/fonts`) | 1080×1920, 30 fps, plans stables (micro-mouvement 2 % max), `xfade` `0.2s`, vignette `PI/4`, audio `-14 LUFS` |
| Contrôle Qualité | `ffprobe` | Vérification résolution `1080×1920`, durée `>= 61s`, piste audio valide |
| Publication (optionnel) | TikTok Content Posting API | Envoi vers la boîte de réception TikTok si `TIKTOK_ACCESS_TOKEN` est défini |

## Structure du projet

```text
tiktok-viral-ai/
├── .github/
│   └── workflows/
│       └── daily_video.yml      # Workflow automatique (cron 06h00 UTC + manuel)
├── assets/
│   └── fonts/
│       └── Montserrat-Black.ttf # Police embarquée (utilisée via fontsdir)
├── data/
│   └── history.json             # Historique des sujets traités (anti-doublon)
├── src/
│   ├── config.py                # Configuration centralisée et constantes
│   ├── topic_selector.py        # Sélection, YouTube Shorts (opt.), Wikipedia & déduplication
│   ├── scriptwriter.py          # Script FR émotionnel 18–22 scènes via gemini-3.5-flash-lite
│   ├── tts_engine.py            # Synthèse vocale edge-tts (Remy / Vivienne, +4%)
│   ├── visual_engine.py         # Images Pollinations 1080×2120 → crop 200px bas + Wikimedia + couverture PNG
│   ├── subtitle_engine.py       # Sous-titres 1–2 mots centrés jaune/cyan Montserrat Black
│   ├── video_editor.py          # Montage FFmpeg stable (2% max), vignette, xfade 0.2s, fontsdir, -14 LUFS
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
