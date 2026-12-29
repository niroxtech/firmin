"""Annonces : quand quelque chose mérite que l'utilisateur soit prévenu (minuteur, appli locale,
rendez-vous…), Firmin le dit à voix haute et l'affiche sur l'écran. Une seule porte d'entrée pour toutes les
sources : en interne `services.notifier.notify(...)`, de l'extérieur POST /api/notify (applis locales).

Garde-fous : pas deux fois la même annonce en 2 minutes, 6 annonces/minute au plus, et la nuit (heures calmes)
seules les urgences sont dites à voix haute ; le reste est seulement affiché et gardé pour « quoi de neuf ? »."""
from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)


class Notifier:
    def __init__(self, services):
        self.sv = services
        self.recent: deque[dict] = deque(maxlen=50)
        self._said: dict[str, float] = {}
        self._times: deque[float] = deque(maxlen=20)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ réglages
    def _cfg(self, key, default):
        return self.sv.settings.get(f"notify.{key}", default)

    def quiet_now(self, now: datetime | None = None) -> bool:
        start, end = int(self._cfg("quiet_start", 23)), int(self._cfg("quiet_end", 8))
        h = (now or datetime.now()).hour
        return (start <= h or h < end) if start > end else (start <= h < end)

    def key(self) -> str:
        """Clé des applis locales qui envoient des annonces (fichier notify_key.txt dans le dossier de Firmin)."""
        f = Path(self.sv.settings.home) / "notify_key.txt"
        try:
            k = f.read_text(encoding="utf-8").strip()
            if k:
                return k
        except OSError:
            pass
        k = secrets.token_urlsafe(24)
        try:
            f.write_text(k, encoding="utf-8")
        except OSError:
            pass
        return k

    # ------------------------------------------------------------------ annonce
    def notify(self, message: str, title: str = "", source: str = "firmin", urgent: bool = False,
               speak: bool | None = None, value: str = "") -> dict:
        message = " ".join(str(message or "").split())[:300]
        if not message:
            return {"ok": False, "raison": "message vide"}
        now = time.time()
        sig = f"{source}|{message}"
        with self._lock:
            if now - self._said.get(sig, 0) < float(self._cfg("dedupe_s", 120)):
                return {"ok": True, "doublon": True}
            self._said[sig] = now
            while self._times and now - self._times[0] > 60:
                self._times.popleft()
            flood = len(self._times) >= int(self._cfg("max_per_minute", 6)) and not urgent
            self._times.append(now)
        quiet = self.quiet_now() and not urgent
        voice = (not quiet and not flood) if speak is None else (speak and not flood)
        item = {"ts": now, "source": source, "title": title, "message": message, "urgent": urgent, "spoken": voice}
        self.recent.append(item)
        try:
            self.sv.audit.record(source, "notify", detail=message[:200], decision="auto",
                                 outcome="spoken" if voice else "shown")
        except Exception:
            pass
        self.sv.events.emit("display", title=title or source, value=value or ("Urgent" if urgent else ""),
                            detail=message[:90], seconds=20 if urgent else 12, icon="")
        if voice:
            self.sv.events.emit("announce", text=("Monsieur, " if not message.lower().startswith("monsieur")
                                                  else "") + message)
        log.info("Annonce (%s%s) : %s", source, ", dite" if voice else ", affichée", message)
        return {"ok": True, "dite": voice}

    def since(self, seconds: float = 12 * 3600) -> list[dict]:
        t = time.time() - seconds
        return [x for x in self.recent if x["ts"] >= t]
