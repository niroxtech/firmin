"""Arrêt d'urgence global : bloque immédiatement outils, missions et voix."""
from __future__ import annotations

import threading
from typing import Callable


class KillSwitch:
    def __init__(self) -> None:
        self._event = threading.Event()
        self._callbacks: list[Callable[[bool], None]] = []
        self.reason = ""

    @property
    def engaged(self) -> bool:
        return self._event.is_set()

    def on_change(self, cb: Callable[[bool], None]) -> None:
        self._callbacks.append(cb)

    def engage(self, reason: str = "Arrêt d'urgence") -> None:
        self.reason = reason
        self._event.set()
        for cb in list(self._callbacks):
            try:
                cb(True)
            except Exception:  # un rappel défaillant ne doit jamais empêcher l'arrêt
                pass

    def release(self) -> None:
        self._event.clear()
        self.reason = ""
        for cb in list(self._callbacks):
            try:
                cb(False)
            except Exception:
                pass
