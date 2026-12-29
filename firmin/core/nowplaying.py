"""Musique en cours → fenêtre « en lecture » qui reste sur l'écran de Firmin tant que la musique joue.

Source : l'API Spotify si le compte est relié (titre, artiste, pochette, progression), sinon les sessions média de
Windows (Spotify, navigateur, YouTube…) lues par un petit script PowerShell qui tourne en tâche de fond.
"""
from __future__ import annotations

import json
import os
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

PS_SCRIPT = Path(__file__).with_name("nowplaying.ps1")
SOURCES = {"spotify": "Spotify", "chrome": "Navigateur", "msedge": "Navigateur", "firefox": "Navigateur",
           "brave": "Navigateur", "opera": "Navigateur", "deezer": "Deezer", "vlc": "VLC", "music": "Musique"}


def source_label(app_id: str) -> str:
    a = (app_id or "").lower()
    for k, v in SOURCES.items():
        if k in a:
            return v
    return app_id.split("!")[0].split(".")[0][:20] if app_id else "Musique"


def card_from(info: dict | None) -> dict | None:
    """Fenêtre « en lecture » d'après {playing, title, artist, source, cover?, progress_ms?, duration_ms?}."""
    if not info or not info.get("playing"):
        return None
    title = (info.get("title") or "").strip()
    artist = (info.get("artist") or "").strip()
    src = info.get("source_label") or source_label(info.get("source", ""))
    card = {"kind": "nowplaying", "title": f"En lecture · {src}", "value": title or "En lecture",
            "detail": artist, "icon": "music", "playing": True}
    if info.get("cover"):
        card["cover"] = info["cover"]
    items = [f"Album : {info['album']}" if info.get("album") else "",
             f"Sur : {info['device']}" if info.get("device") else "",
             f"Volume : {info['volume']} %" if info.get("volume") is not None else "",
             f"Ensuite : {info['next']}" if info.get("next") else ""]
    if any(items):
        card["items"] = [i for i in items if i]
    dur = int(info.get("duration_ms") or 0)
    if dur > 0:
        card["progress_ms"] = int(info.get("progress_ms") or 0)
        card["duration_ms"] = dur
        card["at"] = time.time()
    return card


def _same(a: dict | None, b: dict | None) -> bool:
    """Même morceau, même état : pas besoin de renvoyer la fenêtre (la barre avance côté écran)."""
    keys = ("value", "detail", "title", "cover", "playing", "items")
    return (a is None) == (b is None) and (a is None or all(a.get(k) == b.get(k) for k in keys))


class NowPlaying:
    SPOTIFY_IDLE_S = 30.0
    SPOTIFY_PLAYING_S = 5.0

    def __init__(self, sv, every_s: float = 3.0):
        self.sv = sv
        self.every = every_s
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._windows: dict | None = None       # dernier état lu par le script PowerShell
        self._last: dict | None = None
        self._threads: list[threading.Thread] = []

    # ---------------------------------------------------------------- sources
    def _spotify(self):
        try:
            from ..tools import spotify
            sp = spotify.get(self.sv.settings)
            return sp if sp.connected else None
        except Exception:
            return None

    def _read_windows(self) -> None:
        """Script PowerShell longue durée : une ligne JSON toutes les 2 s (aucune fenêtre)."""
        if sys.platform != "win32" or not PS_SCRIPT.exists():
            return
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        while not self._stop.is_set():
            try:
                self._proc = subprocess.Popen(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS_SCRIPT), "-Every", "2",
                     "-Parent", str(os.getpid())],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags, text=True,
                    encoding="utf-8", errors="replace")
                for line in self._proc.stdout:          # type: ignore[union-attr]
                    if self._stop.is_set():
                        break
                    try:
                        self._windows = json.loads(line)
                    except ValueError:
                        continue
            except Exception as e:
                log.debug("Lecture des sessions média impossible : %s", e)
            if not self._stop.wait(10):                 # script arrêté : on le relance un peu plus tard
                continue

    def current(self) -> dict | None:
        sp = self._spotify()
        # 2 requêtes toutes les 3 s, jour et nuit → Spotify a bloqué Firmin ~7 h (429). Rien ne joue : une
        # requête toutes les 30 s (tout de suite si Windows voit Spotify jouer) ; en lecture : toutes les 5 s.
        w = self._windows or {}
        hint = bool(w.get("playing")) and "spotify" in str(w.get("source", "")).lower()
        now = time.monotonic()
        due = now >= getattr(self, "_sp_next", 0)
        if hint and not getattr(self, "_sp_cur", None):
            due = due or now - getattr(self, "_sp_at", 0) >= self.SPOTIFY_PLAYING_S
        if sp is not None and getattr(sp, "commanded_at", 0) > getattr(self, "_sp_at", 0) + 1:
            due = True
        if sp is not None and due:
            self._sp_at = now
            cur = sp.current()
            self._sp_next = now + (self.SPOTIFY_PLAYING_S if cur else self.SPOTIFY_IDLE_S)
            self._sp_cur = cur
        else:
            cur = getattr(self, "_sp_cur", None) if sp is not None else None
        if sp is not None:
            if cur:
                dev = cur.get("device") or ""
                return {**cur, "source_label": f"Spotify · sur {dev}" if dev and dev != "Web Player (Chrome)"
                        else "Spotify"}
        w = self._windows
        if w and not w.get("error"):
            return w
        return None

    # ---------------------------------------------------------------- boucle
    def _autoplay(self, cur: dict | None) -> None:
        """La musique s'est arrêtée toute seule à la fin du dernier titre : on enchaîne (comme Spotify)."""
        prev, self._prev = getattr(self, "_prev", None), cur
        if not self.sv.settings.get("spotify.autoplay", True) or not prev or not prev.get("playing"):
            return
        if cur and cur.get("playing"):
            return
        dur, pos = int(prev.get("duration_ms") or 0), int(prev.get("progress_ms") or 0)
        if not dur or dur - pos > (self.every + 5) * 1000:   # arrêtée en plein morceau : c'est une pause voulue
            return
        sp = self._spotify()
        if sp is None:
            return
        try:
            what = sp.continue_after(prev)
            if what:
                log.info("Fin de la musique : lecture continue (%s)", what)
        except Exception as e:
            log.info("Lecture continue impossible : %s", e)

    def tick(self) -> None:
        cur = self.current()
        if (cur or {}).get("source_label", "").startswith("Spotify") or getattr(self, "_prev", None):
            self._autoplay(cur if (cur or {}).get("source_label", "").startswith("Spotify") else None)
        card = card_from(cur)
        if _same(card, self._last) and not (card and card.get("duration_ms")):
            return
        if card and self._last and _same(card, self._last):
            # même morceau : on ne renvoie la position que toutes les ~30 s (rattrape une avance rapide)
            if time.time() - self._last.get("at", 0) < 30:
                return
        self._last = card
        self.sv.events.persist("music", card)

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            try:
                self.tick()
            except Exception as e:
                log.debug("Musique en cours : %s", e)

    def start(self) -> None:
        for target, name in ((self._read_windows, "firmin-media-sessions"), (self._loop, "firmin-nowplaying")):
            th = threading.Thread(target=target, name=name, daemon=True)
            th.start()
            self._threads.append(th)
        log.info("Fenêtre « musique en cours » activée")

    def stop(self) -> None:
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.kill()
            except Exception:
                pass
