# Guide d'installation (Windows 11)

Durée : 20 à 40 minutes, surtout du téléchargement (modèles IA : 4 à 25 Go selon votre matériel).

## 1. Prérequis gratuits

| Logiciel | Commande (PowerShell) | Pourquoi |
|---|---|---|
| Python 3.12 | `winget install Python.Python.3.12` | moteur de Firmin |
| Git | `winget install Git.Git` | récupérer le code |
| Ollama | `winget install Ollama.Ollama` | exécuter les modèles IA localement |
| (GPU NVIDIA) pilote récent | via GeForce Experience / nvidia.com | accélération Ollama et Whisper |

Python 3.11 à 3.13 devraient convenir ; **3.12 est conseillé** sous Windows. Les tests automatisés de cette version
ont été lancés avec Python 3.13 sous Linux.

## 2. Récupérer Firmin

```powershell
cd $HOME
git clone https://github.com/niroxtech/firmin.git
cd firmin
```

## 3. Installation automatique

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

Le script : crée `.venv`, installe les dépendances, propose d'installer Ollama, lance l'**audit matériel**,
affiche les modèles recommandés **et leur taille**, puis demande confirmation avant tout téléchargement,
télécharge la voix française (~63 Mo) et termine par `firmin doctor`.

### Installation manuelle (équivalent)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[voice,docs,windows,dev]"
firmin audit
firmin models install
firmin voice download
firmin doctor
```

## 4. Choix des modèles

`firmin audit` détecte CPU, RAM, GPU (VRAM via `nvidia-smi`), espace disque, et recommande :

| Matériel détecté | Dialogue | Voix (rapide) | Missions | Téléchargement |
|---|---|---|---|---|
| GPU NVIDIA ≥ 20 Go | qwen3:30b | qwen3:8b | qwen3:30b | ≈ 25 Go |
| GPU NVIDIA ≥ 10 Go | qwen3:14b | qwen3:8b | qwen3:14b | ≈ 15 Go |
| GPU NVIDIA ≥ 6 Go | qwen3:8b | qwen3:4b | qwen3:8b | ≈ 8 Go |
| CPU, RAM ≥ 32 Go | qwen3:8b | qwen3:4b | qwen3:30b | ≈ 27 Go |
| CPU, RAM ≥ 16 Go | qwen3:4b | qwen3:4b | qwen3:8b | ≈ 8 Go |
| Plus modeste | qwen3:1.7b | qwen3:1.7b | qwen3:4b | ≈ 4 Go |

Plus `nomic-embed-text` (0,3 Go) pour la recherche sémantique dans la mémoire. Aucun téléchargement n'est lancé
si l'espace disque (avec 5 Go de marge) ou la mémoire sont insuffisants (`--force` pour passer outre).
Vous pouvez imposer un modèle : `[llm] chat_model = "mistral-small3.2:24b"` dans `config.toml`.

## 5. Micro et enceinte

Sans réglage, Firmin utilise les périphériques par défaut de Windows. Vérifiez avec `firmin voice mic-test` et
`firmin voice say "Bonsoir"`. Pour en choisir d'autres ou régler l'écho : [AUDIO.md](AUDIO.md).

Les réglages sont dans `%LOCALAPPDATA%\Firmin\config.toml` (créé au premier lancement) et, pour les principaux,
dans l'onglet **Paramètres**. Indiquez votre ville pour la météo :

```toml
[assistant]
city = "Lyon 69001"
```

## 6. Démarrer

```powershell
scripts\start.ps1          # démarre Ollama si besoin, puis Firmin, et ouvre http://127.0.0.1:8765
scripts\autostart.ps1      # (facultatif) lancement à l'ouverture de session
```

## 7. Données et dossiers

| Élément | Emplacement |
|---|---|
| Configuration utilisateur | `%LOCALAPPDATA%\Firmin\config.toml` |
| Base de mémoire | `%LOCALAPPDATA%\Firmin\firmin.db` |
| Journaux | `%LOCALAPPDATA%\Firmin\logs\` |
| Espace de travail, dossiers projets, rapports | `%LOCALAPPDATA%\Firmin\workspace\` |
| Corbeille Firmin (suppressions restaurables) | `%LOCALAPPDATA%\Firmin\trash\` |
| Voix / modèles Whisper | `%LOCALAPPDATA%\Firmin\voices\`, `...\whisper\` |

Sauvegarde : copiez simplement le dossier `%LOCALAPPDATA%\Firmin` (Firmin arrêté).
