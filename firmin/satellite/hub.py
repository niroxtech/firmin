"""Côté serveur : une session vocale (VoiceService) par satellite connecté."""
from __future__ import annotations

import asyncio
import json
import logging
import queue
import secrets
import threading
import time
from typing import Iterator

import numpy as np

from ..voice.audio import resample
from . import FRAME_MS, PROTOCOL_VERSION

log = logging.getLogger(__name__)


def pcm16_to_float(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


def float_to_pcm16(audio: np.ndarray) -> bytes:
    return (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()


class NetworkSource:
    """Trames micro reçues du satellite (alimentées par la boucle WebSocket)."""

    def __init__(self, rate: int = 16000):
        self.rate = rate
        self.frame_len = rate * FRAME_MS // 1000
        self._q: queue.Queue[np.ndarray | None] = queue.Queue(maxsize=600)
        self._buf = np.zeros(0, dtype=np.float32)
        self.frame_time = time.monotonic()
        self.input_rate = rate
        self._closed = False

    def push_pcm(self, data: bytes) -> None:
        audio = pcm16_to_float(data)
        if self.input_rate != self.rate:
            audio = resample(audio, self.input_rate, self.rate)
        self._buf = np.concatenate([self._buf, audio])
        while self._buf.size >= self.frame_len:
            frame, self._buf = self._buf[:self.frame_len], self._buf[self.frame_len:]
            try:
                self._q.put_nowait(frame)
            except queue.Full:
                pass

    def open(self) -> None:
        if self._closed:
            raise RuntimeError("Satellite déconnecté")

    def frames(self) -> Iterator[np.ndarray]:
        while True:
            f = self._q.get()
            if f is None:
                return
            self.frame_time = time.monotonic()
            yield f

    def close(self) -> None:
        self._closed = True
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass


class NetworkOutput:
    """Envoie l'audio de Firmin au satellite et attend sa durée (pour gérer l'interruption)."""

    def __init__(self, send_text, send_bytes):
        self._send_text = send_text
        self._send_bytes = send_bytes
        self._next_id = 0
        self._done: dict[int, threading.Event] = {}

    def play(self, audio: np.ndarray, rate: int, stop: threading.Event) -> bool:
        if audio.size == 0:
            return True
        self._next_id += 1
        aid = self._next_id
        done = self._done.setdefault(aid, threading.Event())
        self._send_text({"type": "audio", "id": aid, "rate": rate})
        self._send_bytes(float_to_pcm16(audio))
        deadline = time.monotonic() + audio.size / rate + 1.5  # marge réseau / mise en mémoire tampon
        while time.monotonic() < deadline and not done.is_set():
            if stop.wait(0.02):
                self._send_text({"type": "stop"})
                self._done.pop(aid, None)
                return False
        self._done.pop(aid, None)
        return True

    def playback_done(self, aid: int) -> None:
        ev = self._done.get(aid)
        if ev:
            ev.set()


class SatelliteHub:
    def __init__(self, services):
        self.sv = services
        self.sessions: dict[str, dict] = {}
        self._engines = None
        self._lock = threading.Lock()

    # Moteurs STT/TTS partagés entre satellites (chargés une seule fois)
    def engines(self):
        with self._lock:
            if self._engines is None:
                factory = getattr(self.sv, "voice_engine_factory", None)
                if factory:
                    self._engines = factory()
                else:
                    from ..voice.stt import WhisperSTT
                    from ..voice.tts import build_tts
                    cfg = self.sv.settings.section("voice")
                    st = cfg.get("stt", {})
                    self._engines = (WhisperSTT(st.get("model", "small"), st.get("device", "auto"),
                                                st.get("compute_type", "auto"),
                                                self.sv.settings.get("assistant.language", "fr"),
                                                st.get("beam_size", 1), str(self.sv.settings.home / "whisper")),
                                     build_tts(self.sv.settings))
            return self._engines

    def authenticate(self, token: str | None) -> str | None:
        if not self.sv.settings.get("satellites.enabled", False) or not token:
            return None
        for name, expected in (self.sv.settings.get("satellites.tokens", {}) or {}).items():
            if secrets.compare_digest(str(expected), token):
                return name
        return None

    def status(self) -> list[dict]:
        return [{**s["voice"].status(), "name": n, "connected_at": s["connected_at"]} for n, s in self.sessions.items()]

    async def serve(self, ws, name: str) -> None:
        """Boucle d'une connexion satellite (appelée par l'endpoint WebSocket)."""
        from ..voice.pipeline import VoiceService
        loop = asyncio.get_running_loop()

        def send_text(obj: dict) -> None:
            asyncio.run_coroutine_threadsafe(ws.send_text(json.dumps(obj, ensure_ascii=False)), loop)

        def send_bytes(data: bytes) -> None:
            asyncio.run_coroutine_threadsafe(ws.send_bytes(data), loop)

        stt, tts = await loop.run_in_executor(None, self.engines)
        source = NetworkSource(self.sv.settings.get("voice.sample_rate", 16000))
        output = NetworkOutput(send_text, send_bytes)
        voice = VoiceService(self.sv, source, stt, tts, output, name=f"satellite:{name}")
        if name in self.sessions:  # reconnexion : on remplace l'ancienne session
            self.sessions[name]["voice"].stop()
        self.sessions[name] = {"voice": voice, "connected_at": time.time()}
        unsubscribe = self.sv.events.subscribe(
            lambda e: send_text({"type": "state", "state": e["state"]}) if e["type"] == "state" else None)
        await ws.send_text(json.dumps({"type": "welcome", "protocol": PROTOCOL_VERSION, "name": name}))
        self.sv.audit.record(f"satellite:{name}", "satellite", detail="connecté")
        voice.start()
        try:
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    source.push_pcm(msg["bytes"])
                elif msg.get("text"):
                    data = json.loads(msg["text"])
                    kind = data.get("type")
                    if kind == "hello":
                        source.input_rate = int(data.get("sample_rate", 16000))
                    elif kind == "listen":
                        voice.trigger_listen()
                    elif kind == "stop":
                        voice.stop_speaking()
                    elif kind == "playback_done":
                        output.playback_done(int(data.get("id", 0)))
        finally:
            unsubscribe()
            voice.stop()
            if self.sessions.get(name, {}).get("voice") is voice:
                self.sessions.pop(name, None)
            self.sv.audit.record(f"satellite:{name}", "satellite", detail="déconnecté")
