# Déléguer le travail de code à Claude Code

Firmin reste 100 % local pour tout le reste. Pour le travail de programmation sur vos projets, il peut confier
la tâche à **Claude Code** installé sur ce PC, avec **votre abonnement Claude** (aucune clé API, aucun coût en plus).

## Installer et vérifier

1. Installez Claude Code (version autonome, recommandée) dans PowerShell :
   `irm https://claude.ai/install.ps1 | iex`, puis lancez `claude` une fois et connectez-vous avec votre compte
   Claude (`/login`). À défaut, Firmin utilise le Claude Code fourni avec l'application de bureau Claude.
2. Vérifiez : `python -m firmin claude check` (installation + projets autorisés), puis
   `python -m firmin claude test` (petite requête de connexion).

## Projets autorisés (liste blanche)

Dans `config.toml` :

```toml
[claude_code.projects]
boutique = 'E:\boutique-web'
```

Aucun autre dossier ne lui est accessible.

## Utilisation

« Firmin, travaille sur boutique et corrige le bug de connexion »
→ « Je demande à Claude Code de travailler sur boutique : … Je lance ? » → « oui »
→ « C'est lancé » … puis, à la fin : « Le travail sur boutique est terminé. <résumé> ».

- « Firmin, travaille sur boutique : explique l'architecture » (commence par explique / analyse / audite / résume…)
  = mode **lecture** : rien n'est modifié.
- « Firmin, où en est le travail ? » → état des travaux.

## Garde-fous

- Confirmation obligatoire à chaque demande (votre code part chez Anthropic, et des fichiers sont modifiés).
- Claude Code tourne en mode non interactif : seuls les outils autorisés passent (lecture, modification de
  fichiers, `git status/diff/log`) ; suppression, `git push`, `git reset --hard`, web : refusés.
  Pour lui permettre de lancer vos tests : `extra_allowed_tools = ["Bash(npm test*)"]`.
- Durée maximale (`timeout_min`), et l'arrêt d'urgence tue le processus.
- Tout est journalisé (audit) ; le résultat complet est ajouté à la conversation dans l'interface.
- Relisez les modifications (`git diff`) avant de les pousser.
