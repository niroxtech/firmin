# Firmin

**Un assistant vocal en français qui tourne sur votre PC Windows, sans abonnement et sans envoyer votre voix dans le cloud.**

> *English: Firmin is a French-first voice assistant for Windows 11. Speech recognition (Whisper), the language
> model (Ollama), speech synthesis (Piper) and memory (SQLite) all run on your own PC. Every risky action needs
> your confirmation. MIT licensed. Early version: feedback is welcome, in French or English.*

Dites « Firmin, quelle heure est-il ? », « Firmin, mets un minuteur de dix minutes » ou « Firmin, range mon dossier
Téléchargements ». Il répond à voix haute, se souvient de ce que vous lui demandez de retenir, et agit sur votre PC
en demandant votre accord dès qu'une action est risquée.

![L'écran animé de Firmin](docs/images/ecran.png)

## État du projet

Version 0.1, jeune et développée par une seule personne. Elle est tirée d'un assistant personnel que son auteur
utilise sur son propre PC. Les tests automatisés passent sous Linux ; **cette version publique n'a pas encore été
installée de zéro sur un PC Windows neuf**. Si quelque chose bloque, ouvrez un ticket : c'est utile.

## Ce qu'il sait faire

- **Conversation** à la voix ou par écrit, avec des réponses lues dès la première phrase.
- **Réponses immédiates** pour l'heure, la date, la météo, les minuteurs, le volume et la musique, sans passer par le modèle.
- **Mémoire** : préférences, décisions, projets et tâches, consultables, modifiables et supprimables dans l'interface.
- **Votre PC** : ouvrir des applications, chercher, lire et ranger des fichiers, lancer un script après confirmation.
- **Web** : recherche avec sources, actualités, Wikipédia.
- **Missions** : il découpe un objectif en étapes, les exécute et écrit un compte rendu.
- **Écran animé** facultatif, **Spotify** facultatif, et **satellites** (un micro et une enceinte dans une autre pièce).
- **Claude Code** facultatif : « Firmin, travaille sur mon-site et corrige le formulaire ».

## Installation (Windows 11)

Il faut Python 3.12, Git et environ 10 à 30 Go libres selon le modèle choisi. Une carte NVIDIA est conseillée, pas obligatoire.

```powershell
git clone https://github.com/niroxtech/firmin.git
cd firmin
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
scripts\start.ps1
```

Le script demande votre accord avant de télécharger les modèles. Détails : [docs/INSTALLATION.md](docs/INSTALLATION.md).

## Vie privée

| Ce qui reste sur votre PC | Ce qui passe par Internet, seulement si vous l'utilisez |
|---|---|
| votre voix et sa transcription | la recherche web et les pages lues |
| les conversations et la mémoire | la météo (Open-Meteo), les actualités, Wikipédia |
| le modèle de langage | Spotify et Claude Code, si vous les activez |

L'interface n'écoute que sur votre PC (`127.0.0.1`). Il n'y a ni télémétrie ni compte à créer pour l'installation de base.

## Sécurité

Chaque action a un niveau : directe, avec confirmation, ou avec autorisation explicite. Les commandes destructrices
connues sont interdites, tout est journalisé, et un arrêt d'urgence coupe tout. Le modèle peut se tromper : lisez ce
qu'il vous demande de confirmer. Détails et limites : [docs/SECURITE.md](docs/SECURITE.md).

## Documentation

[Installation](docs/INSTALLATION.md) · [Utilisation](docs/UTILISATION.md) · [Dépannage](docs/DEPANNAGE.md) ·
[Audio](docs/AUDIO.md) · [Voix](docs/VOIX.md) · [Satellites](docs/SATELLITES.md) · [Spotify](docs/SPOTIFY.md) ·
[Claude Code](docs/CLAUDE_CODE.md) · [Architecture](docs/ARCHITECTURE.md) · [Dépendances et licences](docs/DEPENDANCES.md)

## Contribuer

Les retours d'installation sur Windows sont ce qui aide le plus. Voir [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

Code sous licence [MIT](LICENSE). Les bibliothèques, modèles et voix téléchargés à l'installation ont leur propre
licence ; Piper est sous GPL-3.0. Voir [docs/DEPENDANCES.md](docs/DEPENDANCES.md).
