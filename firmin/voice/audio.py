"""Entrées/sorties audio via sounddevice (PortAudio). Périphériques choisis par nom (ex. « FIFINE », « Bose »)."""
from __future__ import annotations

import logging
import queue
import threading
import time
from contextlib import contextmanager
from typing import Callable, Iterator

import numpy as np

log = logging.getLogger(__name__)


def _sd():
    import sounddevice as sd  # type: ignore
    return sd


# PortAudio fige la liste des périphériques à son démarrage : un micro débranché puis rebranché reste introuvable tant
# qu'il n'est pas relancé (Firmin sourd 4 h ). Le relancer ferme tous les flux : jamais pendant un son.
_pa_lock = threading.Lock()
_playing_now = 0
_generation = 0                    # +1 à chaque relance : les numéros de périphériques gardés ne valent plus rien
_keep_alives: list = []


@contextmanager
def _playing():
    global _playing_now
    with _pa_lock:
        _playing_now += 1
    try:
        yield
    finally:
        with _pa_lock:
            _playing_now -= 1


def refresh_devices() -> bool:
    """Relit la liste des périphériques ; False si un son est en train de jouer (à refaire plus tard)."""
    global _generation
    with _pa_lock:
        if _playing_now:
            return False
        sd = _sd()
        kept = list(_keep_alives)
        for k in kept:
            k.stop()
        try:
            sd._terminate()
        finally:
            _generation += 1
            _keep_alives.extend(kept)           # gardées même si la suite échoue : réessayées à la prochaine relance
            sd._initialize()
        for k in kept:
            try:
                k.start()
            except Exception as e:
                log.warning("Sortie HDMI non rouverte : %s", e)
        log.info("Périphériques audio relus")
        return True


def resolve_device(spec: str | int | None, kind: str) -> int | None:
    """Trouve l'index d'un périphérique d'entrée ('input') ou de sortie ('output') par sous-chaîne du nom.

    Sous Windows, chaque périphérique apparaît pour plusieurs API (MME, DirectSound, WASAPI) : on privilégie WASAPI
    (faible latence) puis MME.
    """
    if spec is None or spec == "":
        return None
    sd = _sd()
    if isinstance(spec, int) or (isinstance(spec, str) and spec.isdigit()):
        return int(spec)
    key = "max_input_channels" if kind == "input" else "max_output_channels"
    apis = {i: a["name"] for i, a in enumerate(sd.query_hostapis())}
    devices = list(enumerate(sd.query_devices()))
    candidates = []
    # « Echo,Bose » : on essaie chaque nom dans l'ordre (ex. Echo Dot en Bluetooth, sinon la Bose)
    for name in [n.strip() for n in str(spec).split(",") if n.strip()]:
        candidates = [(i, d) for i, d in devices if name.lower() in d["name"].lower() and d[key] > 0]
        # Les périphériques virtuels (ex. « fifine Virtual Audio Device ») ne sont pas le vrai micro/haut-parleur :
        # on les écarte sauf si le nom demandé les vise explicitement.
        if "virtual" not in name.lower():
            real = [c for c in candidates if "virtual" not in c[1]["name"].lower()]
            candidates = real or candidates
        if candidates:
            break
    if not candidates:
        log.warning("Périphérique %s « %s » introuvable : utilisation du périphérique par défaut", kind, spec)
        return None
    # Entrée : WASAPI (faible latence, utile à la détection de parole). Sortie : MME, qui accepte n'importe quelle
    # fréquence et laisse Windows rééchantillonner proprement (WASAPI partagé impose 48 kHz et grésille facilement
    # quand Python alimente le flux par petits blocs).
    order = (["Windows WASAPI", "MME", "Windows DirectSound"] if kind == "input"
             else ["MME", "Windows DirectSound", "Windows WASAPI"])
    candidates.sort(key=lambda c: order.index(apis.get(c[1]["hostapi"], "")) if apis.get(c[1]["hostapi"], "") in order
                    else 99)
    return candidates[0][0]


def resample_hq(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Rééchantillonnage limité en bande (FFT) pour un buffer complet : pas de repliement audible, contrairement
    à l'interpolation linéaire. Réservé à la lecture (l'annulation d'écho garde `resample`, plus rapide)."""
    if src_rate == dst_rate or audio.size == 0:
        return audio.astype(np.float32)
    n_out = int(round(audio.size * dst_rate / src_rate))
    spec = np.fft.rfft(audio.astype(np.float64))
    keep = min(spec.size, n_out // 2 + 1)
    out_spec = np.zeros(n_out // 2 + 1, dtype=np.complex128)
    out_spec[:keep] = spec[:keep]
    out = np.fft.irfft(out_spec, n=n_out) * (n_out / audio.size)
    return out.astype(np.float32)


def prepare_playback(audio: np.ndarray, rate: int) -> np.ndarray:
    """Évite les clics : écrêtage doux sous 0 dBFS et fondus de 5 ms aux extrémités."""
    a = np.asarray(audio, dtype=np.float32)
    peak = float(np.max(np.abs(a))) if a.size else 0.0
    if peak > 0.95:
        a = a * (0.95 / peak)
    n = min(a.size // 2, int(rate * 0.005))
    if n > 0:
        ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
        a = a.copy()
        a[:n] *= ramp
        a[-n:] *= ramp[::-1]
    return a


def resample(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or audio.size == 0:
        return audio.astype(np.float32)
    n = int(round(audio.size * dst_rate / src_rate))
    x_old = np.linspace(0.0, 1.0, audio.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, n, endpoint=False)
    return np.interp(x_new, x_old, audio).astype(np.float32)


class MicSource:
    """Flux micro → trames float32 mono de `frame_ms` à `rate` Hz (rééchantillonnage si nécessaire)."""

    def __init__(self, device: str | int | None, rate: int = 16000, frame_ms: int = 30):
        self.device_spec = device
        self.rate = rate
        self.frame_len = rate * frame_ms // 1000
        self._q: queue.Queue[tuple[float, np.ndarray]] = queue.Queue(maxsize=400)
        self.frame_time = time.monotonic()  # instant de capture de la dernière trame renvoyée
        self._stream = None
        self.device_index: int | None = None
        self.device_rate = rate
        self._closed = threading.Event()
        self._lost = False                  # dernière ouverture ratée, ou micro décroché

    def open(self) -> None:
        if self._lost:
            self.close()
            refresh_devices()
        self._lost = True
        self._open()
        self._lost = False

    def _open(self) -> None:
        sd = _sd()
        # Réouverture possible (phrase suivante, reprise après erreur) : on repart d'une file vide
        self._closed.clear()
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        self.device_index = resolve_device(self.device_spec, "input")
        info = sd.query_devices(self.device_index, "input")
        try:
            sd.check_input_settings(device=self.device_index, samplerate=self.rate, channels=1, dtype="float32")
            self.device_rate = self.rate
        except Exception:
            self.device_rate = int(info["default_samplerate"])
        block = self.device_rate * 30 // 1000

        def cb(indata, frames, time_info, status):
            if status:
                log.debug("Audio entrée : %s", status)
            mono = indata[:, 0].copy()
            t_capture = time.monotonic() - frames / self.device_rate
            try:
                self._q.put_nowait((t_capture, mono))
            except queue.Full:
                pass  # on perd des trames plutôt que d'accumuler de la latence

        self._stream = sd.InputStream(device=self.device_index, samplerate=self.device_rate, channels=1,
                                      dtype="float32", blocksize=block, callback=cb)
        self._stream.start()
        log.info("Micro ouvert : %s @ %d Hz", info["name"], self.device_rate)

    def frames(self) -> Iterator[np.ndarray]:
        buf = np.zeros(0, dtype=np.float32)
        buf_t = time.monotonic()  # instant de capture du premier échantillon de buf
        while not self._closed.is_set():
            try:
                t_chunk, chunk = self._q.get(timeout=0.5)
            except queue.Empty:
                if self._stream is not None and not self._stream.active:
                    self._lost = True
                    raise RuntimeError("Le flux micro s'est arrêté (périphérique débranché ?)")
                continue
            if buf.size == 0:
                buf_t = t_chunk
            buf = np.concatenate([buf, resample(chunk, self.device_rate, self.rate)])
            while buf.size >= self.frame_len:
                self.frame_time = buf_t
                yield buf[:self.frame_len]
                buf = buf[self.frame_len:]
                buf_t += self.frame_len / self.rate

    def close(self) -> None:
        self._closed.set()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


class SpeakerOutput:
    """Lecture interruptible par blocs de ~50 ms.

    - `device` accepte plusieurs noms séparés par des virgules (« Echo,Bose ») : le premier présent est utilisé.
    - `preroll_ms` : silence joué avant la voix. Les enceintes Bluetooth (Echo Dot) coupent leur ampli au repos
      et mangent sinon le début de la première syllabe.
    - `reference_sink(samples_16k, t)` : copie de ce qui est joué, horodatée, pour l'annulation d'écho.
    - Si l'enceinte Bluetooth se déconnecte, le périphérique est recherché à nouveau, puis repli sur la sortie
      Windows par défaut.
    """

    def __init__(self, device: str | int | None, preroll_ms: int = 0,
                 reference_sink: Callable[[np.ndarray, float], None] | None = None, ref_rate: int = 16000):
        self.device_spec = device
        self.preroll_ms = preroll_ms
        self.reference_sink = reference_sink
        self.ref_rate = ref_rate
        self.device_index: int | None = None
        self._resolved = False
        self._seen = 0             # relance de PortAudio pour laquelle device_index est valable
        self.last_error = ""
        self.volume = 1.0          # baissé (« ducking ») quand l'utilisateur parle par-dessus Firmin
        self.level_sink: Callable[[float], None] | None = None   # niveau de sa voix (animation de l'écran)

    def _level(self, block: np.ndarray) -> None:
        if self.level_sink is not None and block.size:
            try:
                self.level_sink(float(np.sqrt(np.mean(np.square(block, dtype=np.float32)))))
            except Exception:
                pass

    def _device(self, refresh: bool = False):
        if not self._resolved or refresh or self._seen != _generation:
            self.device_index = resolve_device(self.device_spec, "output")
            self._resolved, self._seen = True, _generation
        return self.device_index

    def play(self, audio: np.ndarray, rate: int, stop: threading.Event) -> bool:
        """Joue l'audio ; renvoie False si interrompu."""
        if audio.size == 0:
            return True
        audio = prepare_playback(audio, rate)
        # pré-roulage seulement si la sortie était au repos (l'ampli Bluetooth se met en veille) :
        # pas de blanc ajouté entre deux phrases d'une même réponse
        idle = time.monotonic() - getattr(self, "_last_end", 0.0) > 2.0
        if self.preroll_ms and idle:
            audio = np.concatenate([np.zeros(int(rate * self.preroll_ms / 1000), np.float32), audio])
        try:
            with _playing():
                return self._play_with_retry(audio, rate, stop)
        finally:
            self._last_end = time.monotonic()

    def play_cue(self, audio: np.ndarray, rate: int) -> None:
        """Son court (accusé de réception) : sans pré-roulage ni fondu, pour qu'il parte immédiatement."""
        try:
            with _playing():
                self._play(np.asarray(audio, np.float32), rate, threading.Event(), self._device())
        except Exception as e:
            log.debug("Son court impossible : %s", e)

    def play_stream(self, chunks, rate: int, stop: threading.Event) -> bool:
        """Joue des morceaux d'audio AU FUR ET À MESURE de leur synthèse (le 1er son part après ~0,2 s au lieu
        d'attendre la phrase entière). Un seul flux audio pour toute la phrase : pas de coupure entre morceaux."""
        with _playing():
            return self._play_stream(chunks, rate, stop)

    def _play_stream(self, chunks, rate: int, stop: threading.Event) -> bool:
        sd = _sd()
        dev = self._device()
        try:
            sd.check_output_settings(device=dev, samplerate=rate, channels=1, dtype="float32")
            out_rate = rate
        except Exception:
            out_rate = int(sd.query_devices(dev, "output")["default_samplerate"])
        idle = time.monotonic() - getattr(self, "_last_end", 0.0) > 2.0
        first, fade = True, int(rate * 0.005)
        try:
            with sd.OutputStream(device=dev, samplerate=out_rate, channels=1, dtype="float32",
                                 latency=0.12) as stream:   # « low » : coupures audibles si le CPU est chargé
                latency = float(getattr(stream, "latency", 0.0) or 0.0)
                if self.preroll_ms and idle:
                    stream.write(np.zeros((int(out_rate * self.preroll_ms / 1000), 1), np.float32))
                for chunk in chunks:
                    if stop.is_set():
                        return False
                    a = np.clip(np.asarray(chunk, np.float32).reshape(-1), -0.95, 0.95)
                    if a.size == 0:
                        continue
                    if first and a.size > fade:
                        a = a.copy()
                        a[:fade] *= np.linspace(0, 1, fade, dtype=np.float32)
                        first = False
                    if out_rate != rate:
                        a = resample(a, rate, out_rate)
                    block = out_rate // 20
                    for i in range(0, a.size, block):
                        if stop.is_set():
                            return False
                        b = a[i:i + block] * self.volume
                        if self.reference_sink is not None:
                            self.reference_sink(resample(b, out_rate, self.ref_rate), time.monotonic() + latency)
                        stream.write(b.reshape(-1, 1))
                        self._level(b)
            return True
        except Exception as e:
            self.last_error = f"Sortie audio : {e}"
            log.warning(self.last_error)
            self._resolved = False   # nouvelle recherche du périphérique à la prochaine phrase
            return False
        finally:
            self._last_end = time.monotonic()

    def _play_with_retry(self, audio: np.ndarray, rate: int, stop: threading.Event) -> bool:
        for attempt in range(2):
            try:
                return self._play(audio, rate, stop, self._device(refresh=attempt > 0))
            except Exception as e:  # périphérique disparu (Bluetooth) : nouvelle recherche puis défaut
                self.last_error = f"Sortie audio : {e}"
                log.warning("%s (tentative %d)", self.last_error, attempt + 1)
        return self._play(audio, rate, stop, None)

    def _play(self, audio: np.ndarray, rate: int, stop: threading.Event, dev) -> bool:
        sd = _sd()
        try:
            sd.check_output_settings(device=dev, samplerate=rate, channels=1, dtype="float32")
            out_rate = rate
        except Exception:
            out_rate = int(sd.query_devices(dev, "output")["default_samplerate"])
            audio = resample_hq(audio, rate, out_rate)
        block = out_rate // 20
        # latence « high » : marge suffisante pour que Python n'affame jamais le flux (sinon grésillements)
        with sd.OutputStream(device=dev, samplerate=out_rate, channels=1, dtype="float32",
                             latency="high") as stream:
            latency = float(getattr(stream, "latency", 0.0) or 0.0)
            for i in range(0, audio.size, block):
                if stop.is_set():
                    return False
                chunk = audio[i:i + block]
                if self.reference_sink is not None:
                    # instant approximatif où ce bloc sortira du haut-parleur côté PC (le retard Bluetooth
                    # supplémentaire est estimé par l'annulation d'écho)
                    t_play = time.monotonic() + latency
                    self.reference_sink(resample(chunk * self.volume, out_rate, self.ref_rate), t_play)
                stream.write((chunk * self.volume).reshape(-1, 1))
                self._level(chunk * self.volume)
        return True


class HdmiKeepAlive:
    """Flux silencieux permanent vers la sortie son de l'écran de Firmin (HDMI). Sans lui, chaque son qui démarre
    sur cette sortie (aperçu vidéo, notification) fait renégocier le lien HDMI : l'écran s'éteint une seconde et le
    début du son est coupé. Le flux ne joue que des zéros (inaudible, quasi aucun processeur)."""

    def __init__(self, spec: str):
        self.spec = spec
        self._stream = None

    def start(self) -> str | None:
        sd = _sd()
        dev = resolve_device(self.spec, "output")
        if dev is None:
            return None
        info = sd.query_devices(dev, "output")
        rate = int(info["default_samplerate"])
        ch = max(1, min(2, int(info["max_output_channels"])))

        def cb(outdata, frames, time_info, status):
            outdata.fill(0)
        self._stream = sd.OutputStream(device=dev, samplerate=rate, channels=ch, dtype="float32",
                                       blocksize=int(rate * 0.1), latency="high", callback=cb)
        self._stream.start()
        if self not in _keep_alives:
            _keep_alives.append(self)
        return info["name"]

    def stop(self) -> None:
        if self in _keep_alives:
            _keep_alives.remove(self)
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
