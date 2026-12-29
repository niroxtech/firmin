# Sécurité et permissions

## Niveaux

| Niveau | Règle | Exemples |
|---|---|---|
| **1 — sans risque** | exécuté directement | lire/chercher des fichiers autorisés, lister un dossier, recherche web, lire une page publique, mémoriser, gérer tâches/projets, ouvrir une application de la liste blanche, ouvrir une URL, écrire un **nouveau** fichier dans l'espace de travail Firmin, simulation de rangement |
| **2 — important** | confirmation (« oui », bouton, ou approbation pendant une mission) | écrire hors de l'espace de travail, remplacer un fichier (une sauvegarde `.bak` est faite), déplacer/renommer, ranger un dossier, créer un dossier hors espace de travail, ouvrir une application hors liste blanche ou un exécutable, toute commande ou script PowerShell, supprimer un souvenir |
| **3 — sensible** | autorisation **explicite** uniquement : bouton de l'interface (avec seconde confirmation) ou phrase « j'autorise l'action N ». Un simple « oui » est refusé. | suppression de fichiers (vers la corbeille Firmin), commandes contenant suppression, arrêt du PC, registre, téléchargement/exécution distante, gestion des utilisateurs, `git push`, `pip install`, redirections d'écriture… |
| **Interdit** | jamais exécuté, même autorisé | `format`, `diskpart`, `bcdedit`, `vssadmin delete`, `cipher /w`, `reg delete HKLM`, `Clear-Disk`, désactivation de Defender ou du pare-feu, `rm -rf /`… |

## Garanties

- **Approbation liée aux arguments exacts** (empreinte SHA-256 de l'outil + arguments) et **à usage unique** :
  approuver « déplacer A » ne permet pas de « déplacer B ». Les demandes expirent après 10 minutes.
- **Bac à sable des fichiers** : seuls les dossiers de `allowed_roots` (+ l'espace de travail) sont accessibles ;
  les chemins sont résolus (`..` et liens symboliques) avant vérification.
- **Suppression réversible** : rien n'est effacé définitivement, les éléments vont dans `Firmin\trash\<date>`.
- **Missions** : mêmes règles ; en plus, ouvrir des applications, supprimer des fichiers et effacer des souvenirs
  y sont désactivés. Une action refusée est signalée au modèle, qui doit poursuivre sans la contourner.
- **Web** : pas d'accès aux adresses locales/privées (protection SSRF), uniquement http(s).
- **Interface** : écoute sur 127.0.0.1 uniquement ; toute requête modifiante exige un jeton de session aléatoire
  injecté dans la page (protection contre les sites web malveillants qui viseraient `localhost`), et l'en-tête
  `Host` doit être local (protection contre le DNS rebinding), ainsi que l'adresse du client. Les réglages modifiables depuis l'interface sont
  sur liste blanche (impossible d'y changer `allowed_roots` ou l'adresse d'écoute).
- **Satellites** : désactivés par défaut ; chaque satellite a un jeton aléatoire distinct, comparé en temps constant,
  révocable (`firmin satellite remove`) ; connexions, déconnexions et jetons refusés sont journalisés. Écouter sur le
  réseau (`host = "0.0.0.0"`) n'expose que le canal satellite : l'interface et l'API refusent toute requête dont
  l'adresse ou l'en-tête `Host` n'est pas local. Le canal satellite n'est pas chiffré : réservez-le à un réseau de confiance.
- **Journalisation** : chaque décision (autorisée, confirmation demandée, refusée, approuvée) et chaque exécution
  est tracée dans la table `audit_log` et dans `logs/firmin.log`.
- **Arrêt d'urgence** : bloque immédiatement toute exécution d'outil, coupe la voix, interrompt la génération,
  met les missions en pause et refuse les demandes en attente.
- **Pas d'opérations financières** : aucun outil de paiement ou de transfert n'existe dans Firmin.

## Limites connues

- La classification des commandes repose sur des motifs ; c'est pour cela que **toute** commande est au minimum
  de niveau 2 : vous voyez le texte exact avant exécution.
- Un script autorisé peut faire ce que son contenu prévoit : Firmin classe le script selon son contenu, mais lisez
  le résumé avant d'approuver.
- Un texte lu sur le web ou dans un fichier peut essayer de manipuler le modèle. Les niveaux de confirmation limitent
  les dégâts, mais ne suppriment pas ce risque.
- Les données (`firmin.db`, journaux, jeton Spotify) ne sont pas chiffrées : elles sont protégées par votre session Windows.
