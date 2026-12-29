# Inventaire des dépendances et licences

Toutes gratuites. L'installation de base n'exige ni compte, ni clé API, ni abonnement (Pocket TTS, facultatif, demande un
compte Hugging Face).

## Logiciels et bibliothèques

| Composant | Rôle | Licence | Obligatoire |
|---|---|---|---|
| Python ≥ 3.11 | langage | PSF | oui |
| [Ollama](https://github.com/ollama/ollama) | exécution locale des modèles | MIT | oui |
| FastAPI / Starlette | API et serveur web local | MIT / BSD-3 | oui |
| Uvicorn | serveur ASGI | BSD-3 | oui |
| Pydantic | validation (via FastAPI) | MIT | oui |
| httpx | client HTTP (Ollama, web) | BSD-3 | oui |
| psutil | audit matériel | BSD-3 | oui |
| websockets | satellites (client et serveur) | BSD-3 | oui |
| SQLite (module `sqlite3` de Python, FTS5) | mémoire persistante | domaine public | oui |
| numpy | traitement audio | BSD-3 | voix |
| sounddevice (+ PortAudio) | micro et enceinte | MIT | voix |
| faster-whisper / CTranslate2 | reconnaissance vocale | MIT / MIT | voix |
| nvidia-cublas-cu12, nvidia-cudnn-cu12 | Whisper sur GPU NVIDIA | licence NVIDIA (redistribuable, gratuite) | gpu (optionnel) |
| speechbrain (ECAPA `spkrec-ecapa-voxceleb`) | reconnaissance de votre voix (optionnelle) | Apache-2.0 (code et modèle) | speaker |
| pocket-tts | voix rapide (option) | MIT (code) | voix |
| qwen-tts + PyTorch (CUDA) | voix naturelle (optionnelle, GPU) | Apache-2.0 / BSD-3 (PyTorch) | qwen |
| kokoro-onnx (+ espeakng-loader, onnxruntime) | synthèse vocale (option) | MIT (kokoro-onnx) / GPL-3.0 (espeak-ng) / MIT (onnxruntime) | voix |
| piper-tts (+ espeak-ng, onnxruntime) | synthèse vocale (voix par défaut) | **GPL-3.0-or-later** (piper ≥ 1.3, espeak-ng) / MIT (onnxruntime) | voix |
| pyttsx3 | voix Windows SAPI de secours | MPL-2.0 | non |
| pywin32 | intégration Windows | PSF | non |
| pypdf / python-docx | lecture PDF / Word | BSD-3 / MIT | non |
| pytest | tests | MIT | développement |

## Modèles

| Modèle | Rôle | Licence |
|---|---|---|
| Qwen3 (1.7b / 4b / 8b / 14b / 30b) | dialogue, voix, missions | Apache-2.0 |
| nomic-embed-text | recherche sémantique | Apache-2.0 |
| Whisper (small, medium, large-v3-turbo) via faster-whisper | transcription | MIT |
| Pocket TTS (modèle `french`) | voix rapide sur CPU | CC-BY-4.0, accès conditionnel gratuit (compte Hugging Face) |
| Qwen3-TTS 12Hz 1.7B VoiceDesign + 0.6B Base | création puis synthèse de la voix de Firmin | Apache-2.0 (Hugging Face `Qwen/…`, ~5 Go) |
| Kokoro-82M v1.0 (int8, voix `bm_george`…) | voix britannique masculine, lit le français | Apache-2.0 ; fichiers sur GitHub `thewh1teagle/kokoro-onnx` (~120 Mo) |
| Piper `fr_FR-tom-medium` | voix française masculine | dépôt `rhasspy/piper-voices` indiqué MIT ; consultez le fichier `MODEL_CARD` de la voix pour la licence du jeu de données |

## Points d'attention

- **GPL de Piper** : sans conséquence pour un usage personnel. Si vous distribuiez un jour Firmin *avec* Piper
  intégré, la distribution devrait respecter la GPL ; le code de Firmin lui-même est sous MIT et charge Piper
  comme dépendance optionnelle.
- Les modèles et les voix ne sont pas inclus dans ce dépôt : ils sont téléchargés depuis leur source d'origine.
