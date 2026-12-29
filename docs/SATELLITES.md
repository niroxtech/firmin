# Satellites : un micro et une enceinte par pièce

Objectif : plus tard, Firmin tourne sur un **serveur** de la maison, et chaque pièce a un petit **satellite**
(micro + haut-parleur) qui ne fait que capter et jouer le son. Le cerveau (IA, mémoire, missions) reste central.

## Ce qui est livré maintenant

- **Côté Firmin** : un point d'entrée WebSocket `/ws/satellite`. Chaque satellite connecté obtient sa propre
  session vocale (mot d'activation, écoute, conversation continue, interruption, arrêt d'urgence), avec sa
  propre conversation. Les moteurs Whisper et Piper sont chargés une seule fois et partagés.
- **Satellite de référence en Python** (`firmin satellite run`) : transforme n'importe quel PC portable,
  mini-PC ou Raspberry Pi avec un micro et une enceinte en satellite. Il fait l'annulation d'écho localement
  et se reconnecte tout seul si le serveur redémarre.
- **Sécurité** : chaque satellite a son propre jeton (révocable), les connexions sont journalisées, et l'ouverture
  au réseau local ne rend PAS l'interface ni l'API accessibles depuis les autres machines.

Testé : échange complet satellite → transcription → réponse → audio renvoyé, via le vrai serveur et le vrai
client WebSocket (micro et enceinte simulés). **Non testé** : un satellite physique sur votre réseau.

## Mise en route

Sur la machine Firmin :

```powershell
firmin satellite add salon            # affiche le jeton et la commande à lancer sur le satellite
```

Puis dans `config.toml` :

```toml
[server]
host = "0.0.0.0"     # écoute sur le réseau local (l'interface reste réservée à cette machine)
```

Autorisez le port 8765 dans le pare-feu Windows (réseau **privé** uniquement), puis redémarrez Firmin.

Sur le satellite (Python + `pip install -e .[voice]`) :

```bash
firmin satellite run --server ws://192.168.1.20:8765 --token <jeton> --name salon --input "USB" --output "Echo"
```

Révoquer : `firmin satellite remove salon`.

## Protocole (pour écrire un firmware ESP32-S3 plus tard)

Connexion : `ws://<serveur>:8765/ws/satellite?token=<jeton>`

| Sens | Message | Contenu |
|---|---|---|
| satellite → Firmin | texte `{"type":"hello","name":"salon","sample_rate":16000,"aec":true}` | à la connexion |
| satellite → Firmin | binaire | micro : PCM 16 bits signé, mono, little-endian, 16 kHz, taille libre (idéalement 20 à 60 ms) |
| satellite → Firmin | texte `{"type":"listen"}` | bouton « parler » (écoute sans mot d'activation) |
| satellite → Firmin | texte `{"type":"stop"}` | bouton « stop » |
| satellite → Firmin | texte `{"type":"playback_done","id":N}` | fin de lecture du message audio N |
| Firmin → satellite | texte `{"type":"welcome","protocol":1,"name":"salon"}` | connexion acceptée |
| Firmin → satellite | texte `{"type":"state","state":"listening"}` | pour une LED : idle, listening, thinking, speaking, stopped… |
| Firmin → satellite | texte `{"type":"audio","id":N,"rate":22050}` puis **un** message binaire | phrase à jouer (PCM 16 bits mono) |
| Firmin → satellite | texte `{"type":"stop"}` | arrêter la lecture immédiatement (interruption) |

Le satellite doit idéalement annuler l'écho localement (c'est ce que fait la puce XMOS du Home Assistant Voice PE,
et ce que fait le client Python).

## Feuille de route vers le matériel dédié (non implémenté)

| Matériel | Voie envisagée | État |
|---|---|---|
| PC / Raspberry Pi + micro USB + enceinte | `firmin satellite run` | **disponible** |
| ESP32-S3 (ex. ESP32-S3-Box, carte + micro I2S) | firmware ESPHome/Arduino qui parle le protocole ci-dessus | à développer (protocole prêt) |
| Home Assistant Voice PE | il dialogue nativement avec Home Assistant (pipeline Assist) ; deux options : (1) Home Assistant relaie vers Firmin déclaré comme agent de conversation, (2) firmware ESPHome modifié parlant directement à Firmin | à étudier quand le serveur sera en place |
| Satellite Wyoming (Raspberry Pi) | adaptateur Wyoming → protocole Firmin | à développer |

Les satellites ne changent rien au reste de Firmin : ils utilisent les mêmes permissions, la même mémoire et le
même arrêt d'urgence (qui coupe aussi la parole de tous les satellites).
