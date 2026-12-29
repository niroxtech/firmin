# Spotify dans Firmin (facultatif)

Avec Spotify connecté, l'écran affiche vos **playlists** comme sous-parties (écosystèmes) de la galaxie MUSIQUE,
et « Firmin, mets ma playlist chill » lance directement la bonne playlist (l'écran plonge dans son écosystème).

Sans Spotify connecté, Firmin fonctionne comme avant : il ouvre Spotify et relance la lecture ; la galaxie MUSIQUE
montre les dossiers de votre dossier Musique.

## Condition imposée par Spotify

Depuis février 2026, Spotify exige un compte **Premium** pour utiliser une appli développeur (son API Web).
Firmin n'ajoute aucun coût : si vous avez déjà Premium, c'est gratuit ; sinon cette option reste désactivée.

## Mise en place (5 minutes, à faire vous-même)

1. Allez sur https://developer.spotify.com/dashboard, connectez-vous, « Create app ».
2. Redirect URI : `http://127.0.0.1:8765/spotify/callback` ; API : « Web API ». Acceptez les conditions.
3. Copiez le **Client ID** (pas besoin du Client Secret : Firmin utilise PKCE).
4. Dans `%LOCALAPPDATA%\Firmin\config.toml` ajoutez :

   ```toml
   [spotify]
   client_id = "votre_client_id"
   ```

5. Relancez Firmin, ouvrez http://127.0.0.1:8765/spotify/login dans le navigateur et acceptez.
   Le jeton est gardé dans `%LOCALAPPDATA%\Firmin\spotify_token.json` (jamais affiché ni envoyé ailleurs).

Droits demandés : lire vos playlists, voir/contrôler la lecture. Chaque lancement de playlist est journalisé.
