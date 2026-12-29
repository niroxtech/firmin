"""Annulation d'écho acoustique (AEC) sans dépendance : Firmin entend ce qu'il dit lui-même.

Problème : la voix de Firmin sortant de l'enceinte (Echo Dot en Bluetooth, Bose…) revient dans le micro.
Sans traitement, elle déclenche de fausses interruptions et pollue la transcription.

Méthode :
1. Chaque bloc envoyé à l'enceinte est copié (rééchantillonné à 16 kHz) dans une **ligne de temps de
   référence** indexée par l'horloge monotone du PC.
2. Le **retard global** enceinte → micro (latence Bluetooth A2DP : typiquement 150 à 300 ms, variable) est estimé
   par GCC-PHAT : par calibrage (`firmin voice calibrate`) puis suivi en continu pendant que Firmin parle.
3. Un **filtre adaptatif NLMS par blocs** (512 coefficients = 32 ms) modélise l'acoustique de la pièce autour
   de ce retard et soustrait l'écho estimé de chaque trame micro.
4. Le niveau d'écho **résiduel** est suivi pendant la parole : l'interruption vocale n'est déclenchée que si la
   voix de l'utilisateur dépasse nettement ce résiduel (voir pipeline.py).
"""
from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np


def gcc_phat(sig: np.ndarray, ref: np.ndarray, max_lag: int) -> tuple[int, float]:
    """Retard (en échantillons, sig en retard sur ref) et confiance (pic / moyenne) par GCC-PHAT."""
    n = 1
    while n < sig.size + ref.size:
        n *= 2
    S = np.fft.rfft(sig, n)
    R = np.fft.rfft(ref, n)
    cross = S * np.conj(R)
    cross /= np.abs(cross) + 1e-12
    cc = np.fft.irfft(cross, n)
    window = cc[:max_lag + 1]  # on ne cherche que des retards positifs (le micro entend APRÈS la lecture)
    lag = int(np.argmax(window))
    conf = float(window[lag] / (np.mean(np.abs(window)) + 1e-12))
    return lag, conf


class ReferenceTimeline:
    """Anneau circulaire à 16 kHz aligné sur time.monotonic() (les silences sont des zéros)."""

    def __init__(self, rate: int = 16000, seconds: float = 8.0):
        self.rate = rate
        self.size = int(rate * seconds)
        self.buf = np.zeros(self.size, dtype=np.float32)
        self.t0 = time.monotonic()
        self.written_until = 0          # index absolu (échantillons depuis t0) du dernier échantillon écrit
        self.last_write = 0.0
        self._lock = threading.Lock()

    def _index(self, t: float) -> int:
        return int(round((t - self.t0) * self.rate))

    def write(self, samples: np.ndarray, t: float) -> None:
        start = self._index(t)
        with self._lock:
            if start > self.written_until:          # silence entre deux écritures
                self._put(self.written_until, np.zeros(min(start - self.written_until, self.size), np.float32))
            start = max(start, self.written_until - samples.size)  # tolère un léger recouvrement d'horloge
            self._put(start, samples.astype(np.float32))
            self.written_until = max(self.written_until, start + samples.size)
            self.last_write = t

    def _put(self, start: int, data: np.ndarray) -> None:
        if data.size >= self.size:
            data = data[-self.size:]
            start += data.size
        i = start % self.size
        end = i + data.size
        if end <= self.size:
            self.buf[i:end] = data
        else:
            k = self.size - i
            self.buf[i:] = data[:k]
            self.buf[:end - self.size] = data[k:]

    def read(self, t_start: float, n: int) -> np.ndarray:
        """Échantillons de référence à partir de l'instant t_start (zéros si hors de la fenêtre écrite)."""
        start = self._index(t_start)
        out = np.zeros(n, dtype=np.float32)
        with self._lock:
            lo = max(start, self.written_until - self.size + 1)
            hi = min(start + n, self.written_until)
            if hi <= lo:
                return out
            idx = np.arange(lo, hi) % self.size
            out[lo - start:hi - start] = self.buf[idx]
        return out

    def active(self, now: float | None = None, hold_s: float = 1.0) -> bool:
        """Vrai si Firmin joue (ou vient de jouer) du son : l'écho peut encore arriver."""
        return (now or time.monotonic()) - self.last_write < hold_s


class EchoCanceller:
    def __init__(self, rate: int = 16000, taps: int = 512, mu: float = 0.5, delay_ms: float = 200.0,
                 max_delay_ms: float = 700.0, track: bool = True):
        self.rate = rate
        self.taps = taps
        self.mu = mu
        self.delay = delay_ms / 1000.0
        self.max_delay = max_delay_ms / 1000.0
        self.track = track
        self.ref = ReferenceTimeline(rate)
        self.w = np.zeros(taps, dtype=np.float64)
        self._mic_hist: deque[tuple[float, np.ndarray]] = deque(maxlen=int(1.5 * rate / 480) + 2)
        self._estimates: deque[float] = deque(maxlen=5)
        self.erle_db = 0.0
        self._last_track = 0.0
        self.residual_levels: deque[float] = deque(maxlen=60)  # ~1,8 s de trames résiduelles
        self._diverged = 0

    # ------------------------------------------------------------------ entrée référence
    def feed_reference(self, samples_16k: np.ndarray, t: float | None = None) -> None:
        self.ref.write(samples_16k, time.monotonic() if t is None else t)

    def reset_filter(self) -> None:
        self.w[:] = 0

    # ------------------------------------------------------------------ traitement micro
    def process(self, frame: np.ndarray, t_capture: float) -> np.ndarray:
        """Renvoie la trame micro débarrassée de l'écho (inchangée si Firmin est silencieux)."""
        if not self.ref.active(t_capture, hold_s=self.delay + 0.5):
            return frame
        n = frame.size
        # référence alignée : [taps-1 échantillons d'historique] + n échantillons
        x = self.ref.read(t_capture - self.delay - (self.taps - 1) / self.rate, n + self.taps - 1).astype(np.float64)
        if not np.any(x):
            return frame
        X = np.lib.stride_tricks.sliding_window_view(x, self.taps)[:, ::-1]  # (n, taps)
        y = X @ self.w
        d = frame.astype(np.float64)
        e = d - y
        norm = float(np.sum(x * x)) / max(1, x.size) * self.taps + 1e-6
        self.w += self.mu * (X.T @ e) / (norm * max(1.0, n / self.taps) * 2.0)
        pd, pe = float(np.mean(d * d)) + 1e-12, float(np.mean(e * e)) + 1e-12
        if self.track:
            self._track_delay(frame, t_capture)
        if pe > pd:  # garde-fou : le filtre ne doit jamais AJOUTER du signal (retard faux, divergence)
            self._diverged += 1
            if self._diverged > 30:
                self.reset_filter()
            self.residual_levels.append(float(np.sqrt(pd)))
            return frame
        self._diverged = 0
        self.erle_db = 0.9 * self.erle_db + 0.1 * 10 * np.log10(pd / pe)
        self.residual_levels.append(float(np.sqrt(pe)))
        return e.astype(np.float32)

    def residual_floor(self) -> float:
        """Niveau typique de l'écho résiduel (20e centile récent) : base du seuil d'interruption."""
        if len(self.residual_levels) < 5:
            return 0.0
        return float(np.percentile(np.array(self.residual_levels), 20))

    # ------------------------------------------------------------------ suivi du retard
    def _track_delay(self, frame: np.ndarray, t: float) -> None:
        self._mic_hist.append((t, frame.copy()))
        if t - self._last_track < 1.5 or len(self._mic_hist) < self._mic_hist.maxlen - 1:
            return
        self._last_track = t
        t0 = self._mic_hist[0][0]
        mic = np.concatenate([f for _, f in self._mic_hist])
        max_lag = int(self.max_delay * self.rate)
        ref = self.ref.read(t0 - self.max_delay, mic.size + max_lag)
        if float(np.sqrt(np.mean(ref * ref))) < 1e-3:
            return
        lag, conf = gcc_phat(np.concatenate([np.zeros(max_lag, np.float32), mic]), ref, max_lag * 2)
        delay = (lag - max_lag) / self.rate + self.max_delay
        # Interprétation : mic[t] ≈ ref[t - delay]
        if conf > 8 and 0.0 <= delay <= self.max_delay:
            self._estimates.append(delay)
            median = float(np.median(self._estimates))
            if abs(median - self.delay) > 0.004 and (len(self._estimates) >= 2 or conf > 15):
                self.delay = median
                self.reset_filter()

    def estimate_delay(self, mic: np.ndarray, t_mic0: float) -> tuple[float, float]:
        """Estimation hors ligne (calibrage) : renvoie (retard en s, confiance)."""
        max_lag = int(self.max_delay * self.rate)
        ref = self.ref.read(t_mic0 - self.max_delay, mic.size + max_lag)
        lag, conf = gcc_phat(np.concatenate([np.zeros(max_lag, np.float32), mic]), ref, max_lag * 2)
        return (lag - max_lag) / self.rate + self.max_delay, conf
