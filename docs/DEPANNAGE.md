# Guide de dépannage

Commencez toujours par `firmin doctor` : il vérifie Python, dépendances, Ollama, modèles, voix et périphériques.
Journaux détaillés : `%LOCALAPPDATA%\Firmin\logs\firmin.log` (option `-v` pour plus de détails).

| Symptôme | Cause probable | Solution |
|---|---|---|
| « Moteur IA indisponible » | Ollama arrêté | Lancez Ollama (icône dans la barre des tâches) ou `ollama serve`. `scripts\start.ps1` le démarre. |
| « Modèle introuvable dans Ollama » | modèle non téléchargé | `firmin models install` ou `ollama pull qwen3:4b` |
| Réponses très lentes | modèle trop gros pour la VRAM/RAM | `firmin audit` ; imposez un modèle plus petit (`[llm] chat_model`, `fast_model`) ; fermez les jeux/logiciels gourmands en VRAM |
| Premier message lent puis rapide | chargement du modèle en mémoire | normal ; `keep_alive = "30m"` garde le modèle chargé |
| Firmin ne réagit pas à « Firmin » | micro non trouvé ou gain trop faible | `firmin voice devices`, `firmin voice mic-test`, ajustez `input_device` et `mic_gain` |
| Il se déclenche tout seul | bruit pris pour de la parole | augmentez `vad_threshold` ; lancez `firmin voice wake-enroll` |
| Il s'interrompt tout seul en parlant | le micro capte l'enceinte | `firmin voice calibrate` ; éloignez l'enceinte du micro ; en dernier recours `barge_in = false` |
| Le début des réponses est coupé | l'enceinte Bluetooth se met en veille | augmentez `output_preroll_ms` (400-500) |
| Un satellite ne se connecte pas | jeton, pare-feu ou `host` | `firmin satellite list` ; `[server] host = "0.0.0.0"` ; port 8765 autorisé sur le réseau privé ; journal : action « satellite » |
| Il coupe mes phrases trop tôt | pauses naturelles | `silence_ms = 1000` |
| Transcriptions fausses | modèle Whisper trop petit | `[voice.stt] model = "medium"` (GPU conseillé) ou `"large-v3-turbo"` |
| Pas de son | mauvaise sortie | `output_device = "Realtek"` ou l'index affiché par `firmin voice devices` ; testez `firmin voice say` |
| Voix qui grésille | flux audio affamé ou mauvais rééchantillonnage | essayez un autre numéro de la même sortie (`firmin voice devices`) |
| `cublas64_12.dll is not found` | bibliothèques CUDA 12 absentes | Firmin bascule seul sur le CPU ; pour le GPU : `.venv\Scripts\pip install -e .[gpu]` |
| `UnicodeEncodeError: charmap` | console Windows en cp1252 | `$env:PYTHONUTF8=1` |
| « Voix Piper absente » / pas d'Internet lors de l'installation | téléchargement impossible | `firmin voice download` plus tard ; en attendant `[voice.tts] engine = "sapi"` (voix Windows « Paul ») |
| Erreur `PortAudio` / `sounddevice` | dépendance audio absente | `pip install -e .[voice]` dans le venv |
| Whisper : erreur CUDA / cuBLAS | bibliothèques CUDA manquantes | Firmin repasse automatiquement sur CPU ; sinon `[voice.stt] device = "cpu"` |
| Recherche web vide | DuckDuckGo limite temporairement les requêtes | Firmin bascule sur Wikipédia ; réessayez plus tard, ou configurez une instance SearXNG locale (`[web] searxng_url`) |
| « Accès refusé hors des dossiers autorisés » | protection | ajoutez le dossier à `[security] allowed_roots` |
| « Action interdite par la politique de sécurité » | commande destructrice (format, diskpart…) | volontaire : exécutez-la vous-même si nécessaire |
| L'interface affiche « Connexion perdue » | Firmin arrêté | relancez `scripts\start.ps1` |
| Port 8765 occupé | autre programme | `firmin serve --port 8766` ou `[server] port` |
| Mission bloquée « attend votre accord » | action de niveau 2/3 | validez ou refusez la demande dans l'Accueil (bandeau jaune/rouge) |
| Mission en pause après redémarrage | arrêt d'urgence ou pause manuelle | onglet Missions → Reprendre |

## Réinitialiser

- Configuration : supprimez `%LOCALAPPDATA%\Firmin\config.toml` (recréé au démarrage).
- Mémoire complète : arrêtez Firmin et déplacez `firmin.db` ailleurs (sauvegarde) — une base vide est créée.
