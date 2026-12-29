# Architecture

```
                ┌────────────────────────── Interface web locale (ui/static) ─────────────────────────┐
                │  Accueil (orbe d'état + chat) · Historique · Projets · Missions · Mémoire · Journaux │
                └──────────────▲─────────────── REST + WebSocket (127.0.0.1, jeton de session) ───────┘
                               │
┌──────────── server/app.py (FastAPI) ────────────┐        ┌──────────── voice/ ─────────────────────────┐
│ routes, garde Host + jeton anti-CSRF,           │        │ audio.py   micro/enceinte (sounddevice)     │
│ diffusion des événements                        │        │ vad.py     VAD adaptatif + segmentation     │
└───────────────▲─────────────────────────────────┘        │ wakeword.py « Firmin » (Whisper)             │
                │                                           │ stt.py     faster-whisper                   │
┌───────────────┴──── core/services.py (assemblage) ────────┤ tts.py     Piper / SAPI                     │
│  events.py  bus d'événements (état : veille, écoute,      │ pipeline.py machine à états + interruption  │
│             réflexion, parole, travail, arrêt)            └──────────────▲──────────────────────────────┘
│  assistant.py  tour de conversation : contexte, mémoire,                 │ respond(voice=True, on_token)
│                boucle d'outils, confirmations                            │
│  persona.py    personnalité + règles anti-hallucination ─────────────────┘
├───────────────┬───────────────────┬───────────────────────┬──────────────────────────────┐
│ llm/          │ memory/           │ tools/                │ security/                    │
│ ollama_client │ db.py  SQLite WAL │ base.py registre,     │ permissions.py 3 niveaux,    │
│ models.py     │ store.py CRUD     │   schémas, exécution  │   approbations à usage unique│
│  sélection    │ indexer.py vecteurs│ memory_tools, files, │ guard.py bac à sable chemins,│
│ hardware.py   │ extractor.py tri  │ system_tools, web     │   classement des commandes   │
│  audit        │  des souvenirs    │                       │ audit.py journal · killswitch│
├───────────────┴───────────────────┴───────────────────────┴──────────────────────────────┤
│ missions/manager.py  planification → étapes persistées → approbations → reprise → rapport  │
├────────────────────────────────────────────────────────────────────────────────────────────┤
│ config/ default.toml + %LOCALAPPDATA%\Firmin\config.toml + variables FIRMIN__SECTION__CLE  │
└────────────────────────────────────────────────────────────────────────────────────────────┘
```

## Principes

- **Composants indépendants** reliés par `Services` (injection simple) : chaque brique se teste isolément
  (faux Ollama, fausse source audio, faux lanceur d'applications).
- **Toute action passe par `ToolRegistry.execute`**, qui calcule le niveau de risque *à partir des arguments*
  (ex. écrire dans l'espace de travail = 1, dans Documents = 2, remplacer un fichier = 2, supprimer = 3), consulte
  `PermissionManager`, exécute, puis journalise. Aucun outil n'est appelé autrement.
- **Une seule source de vérité : SQLite** (mode WAL) pour la mémoire, l'historique, les missions, les étapes,
  les approbations et l'audit. Les missions sont donc reprenables après un arrêt brutal.
- **Diffusion** : les jetons du modèle sont découpés en phrases (`SentenceChunker`) envoyées à la synthèse
  pendant que la suite est générée, ce qui réduit le délai avant la première parole.
- **Interface sans build** : HTML/CSS/JS natifs, aucune ressource externe (fonctionne hors ligne).

## Tour de conversation

1. Confirmation en attente ? (« oui », « non », « j'autorise l'action N ») → exécution ou refus.
2. Contexte : persona + date + projet actif + souvenirs pertinents (FTS5 + vecteurs, filtrés par projet).
3. Boucle d'outils (6 tours max) ; résultats renvoyés au modèle ; actions en attente signalées.
4. Réponse enregistrée ; extraction des souvenirs durables en arrière-plan (modèle rapide, JSON contraint).

## Pipeline vocal

`passive` (attend « Firmin ») → `active` (écoute la commande) → `busy` (réflexion, puis parole diffusée) →
`followup` (12 s d'écoute sans mot d'activation) → `passive`. Chaque trame micro passe d'abord par l'annulation
d'écho (`aec.py`) qui soustrait la voix de Firmin rejouée par l'enceinte (retard Bluetooth estimé et suivi).

## Satellites

`satellite/hub.py` crée un `VoiceService` par satellite connecté, avec une source et une sortie réseau à la place
du micro et de l'enceinte locaux. Le même pipeline vocal sert donc le PC et toutes les pièces. Voir SATELLITES.md.
