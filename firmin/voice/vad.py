"""Détection d'activité vocale (énergie adaptative) et segmentation des énoncés."""
from __future__ import annotations

from collections import deque

import numpy as np


def rms(frame: np.ndarray) -> float:
    if frame.size == 0:
        return 0.0
    f = frame.astype(np.float32)
    return float(np.sqrt(np.mean(f * f)))


class EnergyVAD:
    """VAD robuste et sans dépendance : seuil = max(seuil fixe, k × plancher de bruit adaptatif)."""

    def __init__(self, threshold: float = 0.012, noise_factor: float = 2.5, adapt_rate: float = 0.02):
        self.base_threshold = threshold
        self.noise_factor = noise_factor
        self.adapt_rate = adapt_rate
        self.noise_floor: float | None = None
        # Mode musique (une enceinte joue) : le fond n'est plus du silence. Le plancher classique ne monte jamais
        # (chaque trame de musique passe pour de la parole) → on prend aussi le bas des niveaux des 3 dernières
        # secondes : votre voix doit dépasser la musique, pas seulement le silence.
        self.music_mode = False
        self.music_factor = 2.0
        self._recent: deque[float] = deque(maxlen=100)
        # Plancher glissant : le bas (10e percentile) des 30 dernières secondes. Une musique au lancement ne fige
        # plus un seuil 3× trop haut : dès qu'elle s'arrête, le seuil redescend. Plafond : jamais plus haut que
        # max_noise_floor, pour qu'une voix normale passe toujours.
        self.max_noise_floor = 0.03
        self._window: deque[float] = deque(maxlen=1000)
        self._n = 0
        self._low: float | None = None

    def calibrate(self, frames: list[np.ndarray]) -> float:
        levels = sorted(rms(f) for f in frames) or [0.0]
        self.noise_floor = min(levels[len(levels) // 2], self.max_noise_floor)
        return self.noise_floor

    @property
    def threshold(self) -> float:
        nf = min(self.noise_floor or 0.0, self.max_noise_floor)
        if self._low is not None:
            nf = min(nf, self._low)
        th = max(self.base_threshold, nf * self.noise_factor)
        if self.music_mode and len(self._recent) >= 10:      # 300 ms suffisent (après une baisse de la musique)
            th = max(th, sorted(self._recent)[len(self._recent) // 5] * self.music_factor)
        return th

    def rebase(self) -> None:
        """La musique vient de baisser : on oublie les niveaux d'avant, le seuil se recale sur les 300 ms suivantes."""
        self._recent.clear()

    def is_speech(self, frame: np.ndarray) -> bool:
        level = rms(frame)
        self._recent.append(level)
        self._window.append(level)
        self._n += 1
        if self._n % 100 == 0 and len(self._window) >= 300:          # toutes les 3 s
            self._low = sorted(self._window)[len(self._window) // 10]
        speech = level > self.threshold
        if not speech:
            nf = self.noise_floor if self.noise_floor is not None else level
            self.noise_floor = (1 - self.adapt_rate) * nf + self.adapt_rate * level
        return speech


class UtteranceSegmenter:
    """Transforme un flux de trames en énoncés complets (pré-roll, fin sur silence, durée max)."""

    def __init__(self, vad: EnergyVAD, sample_rate: int = 16000, frame_ms: int = 30, silence_ms: int = 700,
                 min_speech_ms: int = 250, max_utterance_s: float = 30.0, preroll_ms: int = 300):
        self.vad = vad
        self.sr = sample_rate
        self.frame_ms = frame_ms
        self.silence_frames = max(1, silence_ms // frame_ms)
        self.min_speech_frames = max(1, min_speech_ms // frame_ms)
        self.max_frames = int(max_utterance_s * 1000 / frame_ms)
        self.preroll: deque[np.ndarray] = deque(maxlen=max(1, preroll_ms // frame_ms))
        self.reset()

    def reset(self) -> None:
        self.active = False
        self.frames: list[np.ndarray] = []
        self.speech_frames = 0
        self.silence_run = 0
        self.preroll.clear()

    @property
    def in_speech(self) -> bool:
        return self.active

    def feed(self, frame: np.ndarray) -> np.ndarray | None:
        """Renvoie un énoncé (float32 mono) quand il est terminé, sinon None."""
        speech = self.vad.is_speech(frame)
        if not self.active:
            self.preroll.append(frame)
            if speech:
                self.active = True
                self.frames = list(self.preroll)
                self.speech_frames = 1
                self.silence_run = 0
            return None
        self.frames.append(frame)
        if speech:
            self.speech_frames += 1
            self.silence_run = 0
        else:
            self.silence_run += 1
        if self.silence_run >= self.silence_frames or len(self.frames) >= self.max_frames:
            enough = self.speech_frames >= self.min_speech_frames
            audio = np.concatenate(self.frames).astype(np.float32) if enough else None
            self.reset()
            return audio
        return None
