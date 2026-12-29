"""Satellites réseau : micro + enceinte déportés (une pièce = un satellite), cerveau sur le PC ou le serveur.

Protocole (WebSocket `ws://<hôte>:<port>/ws/satellite?token=<jeton>`), voir docs/SATELLITES.md :
- satellite → Firmin : texte JSON {"type":"hello","name":"salon","sample_rate":16000,"aec":true}
                       binaire : PCM 16 bits signé, mono, little-endian, 16 kHz (taille libre)
                       texte JSON {"type":"listen"} (bouton) · {"type":"stop"} · {"type":"playback_done","id":n}
- Firmin → satellite : texte JSON {"type":"welcome"} · {"type":"state","state":"listening"} ·
                       {"type":"audio","id":n,"rate":22050} suivi d'UN message binaire PCM 16 bits mono ·
                       {"type":"stop"} (interrompre la lecture)
"""
PROTOCOL_VERSION = 1
FRAME_MS = 30
