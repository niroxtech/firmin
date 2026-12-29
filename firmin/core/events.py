"""Bus d'événements interne (thread-safe) : état de Firmin, jetons, missions, approbations."""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any, Callable

log = logging.getLogger(__name__)

STATES = {"starting", "idle", "listening", "transcribing", "thinking", "speaking", "working", "error", "stopped"}


class EventBus:
    def __init__(self, history: int = 300):
        self._subs: list[Callable[[dict], None]] = []
        self._lock = threading.Lock()
        self.recent: deque[dict] = deque(maxlen=history)
        self.state = "idle"
        self.state_detail = ""
        self.persistent: dict[str, dict] = {}

    def subscribe(self, cb: Callable[[dict], None]) -> Callable[[], None]:
        with self._lock:
            self._subs.append(cb)

        def unsubscribe() -> None:
            with self._lock:
                if cb in self._subs:
                    self._subs.remove(cb)
        return unsubscribe

    def emit(self, type_: str, **data: Any) -> None:
        evt = {"type": type_, "ts": time.time(), **data}
        if type_ not in {"token", "audio_level", "voice_level"}:
            self.recent.append(evt)
        with self._lock:
            subs = list(self._subs)
        for cb in subs:
            try:
                cb(evt)
            except Exception:
                log.exception("Abonné d'événement en échec")

    # ------------------------------------------------- fenêtres qui durent (musique en cours, minuteur…)
    def persist(self, key: str, card: dict | None) -> None:
        """Fenêtre affichée tant qu'un état dure : l'écran la remontre dès qu'aucune fenêtre de demande n'est visible.
        `card=None` la retire. Ré-envoyée à l'écran à chaque (re)connexion."""
        with self._lock:
            if card is None:
                if self.persistent.pop(key, None) is None:
                    return
            else:
                if self.persistent.get(key) == card:
                    return
                self.persistent[key] = card
        self.emit("persist", key=key, card=card)

    def persistent_cards(self) -> dict:
        with self._lock:
            return dict(self.persistent)

    def set_state(self, state: str, detail: str = "") -> None:
        if state not in STATES:
            raise ValueError(state)
        if state != self.state or detail != self.state_detail:
            self.state, self.state_detail = state, detail
            self.emit("state", state=state, detail=detail)
