# Guide d'utilisation

## Parler à Firmin

| Vous dites | Effet |
|---|---|
| « Firmin, quelle heure est-il ? » | mot d'activation + question dans la même phrase |
| « Firmin. » | Firmin répond « Oui, Monsieur ? » et écoute |
| (après une réponse, sans mot d'activation, dans les 12 s) « Et demain ? » | conversation continue |
| « Firmin… » pendant qu'il répond | interruption : il se tait et vous écoute |
| « Stop » / « Tais-toi » | arrêt de la parole |
| « Arrêt d'urgence » | stoppe voix, outils et missions ; refuse les demandes en attente |
| « Oui » / « Non » | confirme ou refuse une action de niveau 2 en attente |
| « J'autorise l'action 12 » | autorisation explicite d'une action de niveau 3 |

Le bouton **🎙 Parler** de l'interface déclenche l'écoute sans mot d'activation. La case **Réponses vocales**
fait lire à voix haute les réponses aux messages écrits.

## Écrire

Onglet **Accueil** : Entrée pour envoyer, Maj+Entrée pour aller à la ligne. Les outils utilisés et les sources
web s'affichent sous chaque réponse. **Interrompre** arrête la génération en cours.

## Projets

Créez un projet (onglet **Projets**) puis choisissez-le dans **Projet actif** (barre latérale). Tant qu'il est
actif, Firmin n'utilise que la mémoire globale et celle de ce projet ; les rapports de mission vont dans son
dossier. Vous pouvez aussi dire : « Crée le projet Atelier », « Ajoute une tâche à Atelier : valider le prix »,
« Note la décision : abonnement à 19 € », « Fais le point sur Atelier ».

## Mémoire

Firmin mémorise automatiquement les informations **durables** (préférences, décisions, objectifs, faits
importants) et ignore les banalités. Dans l'onglet **Mémoire** : rechercher, filtrer, modifier le texte (cliquez
dedans), changer le statut (passer en *obsolète* une information dépassée), supprimer. Demandes vocales :
« Retiens que… », « Qu'est-ce que tu sais sur… », « Oublie… » (suppression soumise à confirmation).

Statuts : **temporaire** (devient obsolète après 48 h), **important**, **confirmé** (décisions validées),
**hypothèse**, **obsolète** (conservé mais jamais injecté dans le contexte).

## Missions autonomes

Onglet **Missions** (ou `firmin mission "objectif" --project Nom`). Exemple :

> Compare les logiciels libres de gestion de photos, relève leurs points forts, prépare une synthèse
> et enregistre-la dans le dossier du projet.

Firmin planifie 2 à 8 étapes, les exécute avec ses outils (recherche web, lecture de pages et de fichiers,
mémoire, tâches), réessaie une étape en échec, puis rédige un compte rendu (synthèse, faits sourcés vs
hypothèses, incertitudes, prochaines étapes, sources) enregistré en Markdown. Pause, reprise et annulation sont
disponibles. Si une étape a besoin d'une action de niveau 2 ou 3, la mission passe en **« attend votre accord »**
et la demande apparaît dans l'Accueil. En mission, Firmin ne peut ni ouvrir d'applications, ni supprimer de
fichiers, ni effacer de souvenirs.

## Actions sur Windows

Exemples : « Ouvre la calculatrice », « Ouvre youtube.com », « Cherche mes PDF contenant "devis" dans
Documents », « Range mon dossier Téléchargements » (simulation d'abord, puis confirmation), « Crée un dossier
Clients dans Documents » (confirmation), « Lance le script sauvegarde.ps1 » (confirmation).

Dossiers accessibles par défaut : Documents, Bureau, Téléchargements et l'espace de travail Firmin
(`[security] allowed_roots` pour en changer). Les suppressions vont dans la corbeille Firmin (restaurables).

## Arrêt d'urgence

Bouton rouge de la barre latérale, ou « arrêt d'urgence » à voix haute : voix coupée, génération interrompue,
missions mises en pause, demandes en attente refusées, plus aucun outil exécuté. Le lever ne relance pas les
missions : reprenez-les manuellement.

## Journaux

Onglet **Journaux** : chaque appel d'outil, décision de permission, approbation, mission, modification de
mémoire ou de configuration, avec horodatage et origine (chat, voix, mission, interface). Fichiers texte :
`%LOCALAPPDATA%\Firmin\logs\firmin.log`.
