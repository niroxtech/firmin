"""Satellite de référence en Python (PC secondaire, Raspberry Pi…) : micro + enceinte locaux, cerveau distant.

    firmin satellite run --server ws://192.168.1.20:8765 --token <jeton> --input FIFINE --output Echo

L'annulation d'écho est faite ici, au plus près du micro et de l'enceinte.
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time

import numpy as np

from .hub import float_to_pcm16, pcm16_to_float

log = logging.getLogger(__name__)


class SatelliteClient:
    def __init__(self, server: str, token: str, name: str = "satellite", input_device=None, output_device=None,
                 rate: int = 16000, aec_delay_ms: float = 200, preroll_ms: int = 300, use_aec: bool = True):
        self.url = server.rstrip("/") + f"/ws/satellite?token={token}"
        self.name = name
        self.rate = rate
        self.input_device = input_device
        self.output_device = output_device
        self.preroll_ms = preroll_ms
        self.aec = None
        if use_aec:
            from ..voice.aec import EchoCanceller
            self.aec = EchoCanceller(rate, delay_ms=aec_delay_ms)
        self._play_q: queue.Queue = queue.Queue()
        self._stop_play = threading.Event()
        self._closed = threading.Event()

    def run(self) -> None:
        from websockets.sync.client import connect  # fourni par uvicorn[standard]
        backoff = 2
        while not self._closed.is_set():
            try:
                with connect(self.url, max_size=None, open_timeout=10) as ws:
                    backoff = 2
                    self._session(ws)
            except Exception as e:
                log.error("Connexion au serveur Firmin impossible : %s (nouvel essai dans %d s)", e, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 30)

    def close(self) -> None:
        self._closed.set()

    def _session(self, ws) -> None:
        from ..voice.audio import MicSource, SpeakerOutput
        ws.send(json.dumps({"type": "hello", "name": self.name, "sample_rate": self.rate, "aec": bool(self.aec)}))
        mic = MicSource(self.input_device, self.rate)
        out = SpeakerOutput(self.output_device, self.preroll_ms, self.aec.feed_reference if self.aec else None,
                            self.rate)
        mic.open()
        alive = threading.Event()
        alive.set()

        def uplink():
            try:
                for frame in mic.frames():
                    if not alive.is_set():
                        return
                    if self.aec is not None:
                        frame = self.aec.process(frame, mic.frame_time)
                    ws.send(float_to_pcm16(frame))
            except Exception as e:
                log.error("Micro / envoi : %s", e)
                alive.clear()

        def player():
            while alive.is_set():
                try:
                    aid, rate, audio = self._play_q.get(timeout=0.5)
                except queue.Empty:
                    continue
                self._stop_play.clear()
                out.play(audio, rate, self._stop_play)
                try:
                    ws.send(json.dumps({"type": "playback_done", "id": aid}))
                except Exception:
                    return

        threading.Thread(target=uplink, daemon=True).start()
        threading.Thread(target=player, daemon=True).start()
        pending = None
        try:
            for msg in ws:
                if isinstance(msg, bytes):
                    if pending:
                        self._play_q.put((pending["id"], pending["rate"], pcm16_to_float(msg)))
                        pending = None
                    continue
                data = json.loads(msg)
                if data["type"] == "audio":
                    pending = data
                elif data["type"] == "stop":
                    self._stop_play.set()
                    while not self._play_q.empty():
                        self._play_q.get_nowait()
                elif data["type"] == "welcome":
                    log.info("Connecté à Firmin en tant que « %s »", data.get("name"))
        finally:
            alive.clear()
            mic.close()
