"""Musique baissée pendant qu'on parle à Firmin : dès « Firmin », le volume Spotify descend (il entend mieux la
commande, vous entendez mieux sa réponse), puis remonte quand il a fini. Rien ne change si Spotify n'est pas relié
ou si rien ne joue. Si la commande a changé le volume entre-temps (« mets le volume à 30 »), on ne le remet pas."""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)


class MusicDuck:
    def __init__(self, sv, level: float = 0.15, max_s: float = 40.0):
        self.sv = sv
        self.level = level
        self.paused = False                 # volume déjà bas : courte pause plutôt qu'une baisse
        self.max_s = max_s
        self.saved: int | None = None       # volume d'avant
        self.low: int | None = None         # volume baissé qu'on a mis
        self.at = 0.0
        self._lock = threading.Lock()
        self._unsub = None

    def _sp(self):
        if "spotify" not in (getattr(getattr(self.sv, "tools", None), "tools", None) or {}):
            return None
        from ..tools import spotify
        sp = spotify.get(self.sv.settings)
        return sp if sp.connected else None

    def start(self) -> None:
        self._unsub = self.sv.events.subscribe(self._on_event)

    def stop(self) -> None:
        if self._unsub:
            self._unsub()
        self.restore()

    def _on_event(self, evt: dict) -> None:
        if evt.get("type") == "voice" and evt.get("action") == "wake":
            threading.Thread(target=self.duck, daemon=True, name="music-duck").start()
        elif evt.get("type") == "voice" and evt.get("action") == "mode" and evt.get("mode") == "passive":
            threading.Thread(target=self.restore, daemon=True, name="music-unduck").start()
        elif evt.get("type") == "state" and evt.get("state") in ("idle", "stopped"):
            # la fin de la réflexion passait par « idle » et la musique remontait pendant sa réponse et
            # pendant les 8 s d'écoute qui suivent : il entendait la chanson. On attend qu'il se rendorme.
            voice = getattr(self.sv, "voice", None)
            if evt.get("state") == "stopped" or voice is None or getattr(voice, "mode", "passive") == "passive":
                threading.Thread(target=self.restore, daemon=True, name="music-unduck").start()

    def _active(self, sp) -> dict | None:
        devs = [d for d in sp.devices() if d.get("is_active")]
        return devs[0] if devs else None

    def duck(self) -> None:
        with self._lock:
            if self.saved is not None and time.time() - self.at < self.max_s:
                return
            try:
                sp = self._sp()
                if sp is None:
                    return
                cur = sp.current()
                dev = self._active(sp) if cur and cur.get("playing") else None
                if not dev or not dev.get("supports_volume"):
                    return
                vol = int(dev.get("volume_percent") or 0)
                # baisse forte (15 %) : la fin de votre phrase doit s'entendre par-dessus la musique, sinon il
                # enregistrait la chanson jusqu'à la limite (47 s )
                low = max(5, int(vol * self.level))
                if vol - low < 8:                          # déjà bas : courte pause, reprise après sa réponse
                    sp.pause()
                    self.paused, self.saved, self.low, self.at = True, vol, vol, time.time()
                else:
                    sp.volume(low)
                    self.saved, self.low, self.at = vol, low, time.time()
                self._rebase()
            except Exception as e:
                log.debug("Baisse de la musique impossible : %s", e)

    def _rebase(self) -> None:
        """Le fond sonore vient de baisser : l'écoute recalcule son seuil sur les 300 ms qui suivent la baisse,
        pour entendre la fin de votre phrase au lieu de garder le seuil d'avant (musique forte)."""
        voice = getattr(self.sv, "voice", None)
        vad = getattr(voice, "vad", None)
        if vad is not None and hasattr(vad, "rebase"):
            time.sleep(0.25)            # le temps que l'enceinte baisse vraiment
            vad.rebase()

    def restore(self) -> None:
        with self._lock:
            if self.saved is None:
                return
            saved, low, paused = self.saved, self.low, self.paused
            self.saved = self.low = None
            self.paused = False
            try:
                sp = self._sp()
                if sp is None:
                    return
                if paused:
                    sp.resume()
                    return
                dev = self._active(sp)
                if dev and int(dev.get("volume_percent") or 0) == low:   # personne n'a touché au volume entre-temps
                    sp.volume(saved)
            except Exception as e:
                log.debug("Remise du volume impossible : %s", e)
