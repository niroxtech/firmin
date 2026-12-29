"""Empêche Windows de mettre l'écran en veille (et le PC en veille) tant que Firmin tourne.

`SetThreadExecutionState` est lié au fil qui l'appelle : on le garde dans un fil dédié, vivant jusqu'à `stop()`.
Windows ne sait pas garder un seul moniteur allumé : tous les écrans restent allumés pendant ce temps.
"""
from __future__ import annotations

import logging
import sys
import threading

log = logging.getLogger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


class KeepAwake:
    def __init__(self, display: bool = True, set_state=None):
        self.flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | (ES_DISPLAY_REQUIRED if display else 0)
        self._set_state = set_state
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.active = False

    def _api(self):
        if self._set_state is not None:
            return self._set_state
        if sys.platform != "win32":
            return None
        import ctypes
        fn = ctypes.windll.kernel32.SetThreadExecutionState
        fn.argtypes = [ctypes.c_uint32]
        fn.restype = ctypes.c_uint32
        return fn

    def _run(self, api) -> None:
        ok = bool(api(self.flags))
        self.active = ok
        if ok:
            log.info("Mise en veille de l'écran désactivée tant que Firmin tourne")
        else:
            log.warning("Impossible d'empêcher la mise en veille de l'écran")
        while not self._stop.wait(60):          # rafraîchi chaque minute, par sécurité
            api(self.flags)
        api(ES_CONTINUOUS)                       # relâché : Windows reprend ses délais habituels
        self.active = False

    def start(self) -> bool:
        api = self._api()
        if api is None or self._thread is not None:
            return False
        self._thread = threading.Thread(target=self._run, args=(api,), daemon=True, name="firmin-keep-awake")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
