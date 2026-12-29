"""Reconnaissance vocale locale avec faster-whisper (CTranslate2, licence MIT)."""
from __future__ import annotations

import logging
import re
import threading

import numpy as np

log = logging.getLogger(__name__)


class WhisperSTT:
    def __init__(self, model: str = "small", device: str = "auto", compute_type: str = "auto",
                 language: str = "fr", beam_size: int = 1, download_root: str | None = None):
        self.model_name = model
        self.device = device
        self.compute_type = compute_type
        self.language = language
        self.beam_size = beam_size
        self.download_root = download_root
        self._model = None
        self._lock = threading.Lock()
        self.min_free_vram_mib = 600
        self.gpu_beam_size = 5          # sur la carte graphique, la recherche en faisceau coûte ~50 ms et entend mieux
        self.stall_s = 4.0              # au-delà, la carte graphique est saturée (modèle de conversation) : processeur
        self.active_device = ""
        # au démarrage, la voix et le modèle de conversation se chargent en même temps sur la carte : une
        # transcription y a pris 11-12 s et Whisper restait ensuite sur le processeur (≈10 s par phrase d'attente).
        self.startup_grace_s = 90.0     # pas de bascule pendant le démarrage
        self.stall_strikes = 2          # il faut 2 transcriptions lentes de suite pour basculer
        self.gpu_retry_s = 180.0        # sur le processeur après une saturation : on retente la carte toutes les 3 min
        self._loaded_at = 0.0
        self._slow = 0
        self._cpu_since = 0.0

    def load(self):
        if self._model is None:
            from faster_whisper import WhisperModel  # type: ignore
            device, ctype = self.device, self.compute_type
            if device == "auto":
                # Carte graphique si ses bibliothèques sont là ET s'il reste de la place à côté du modèle de
                # conversation : ~0,4 Go pour Whisper small, 6× plus rapide que le processeur (≈250 ms au lieu
                # de ≈1,5 s par phrase, mesuré sur ce PC).
                free = _free_vram_mib()
                device = "cuda" if _cuda_available() and (free is None or free >= self.min_free_vram_mib) else "cpu"
                if device == "cpu":
                    log.info("Whisper sur le processeur (mémoire graphique libre : %s Mo)", free)
            elif device == "cuda":
                _register_nvidia_dlls()
            if ctype == "auto":
                ctype = "int8_float16" if device == "cuda" else "int8"
            log.info("Chargement Whisper %s (%s, %s)…", self.model_name, device, ctype)
            import time as _t
            self._loaded_at = _t.monotonic()
            self.active_device = device
            import os
            threads = max(1, (os.cpu_count() or 4) * 3 // 4) if device == "cpu" else 0   # 12 sur 16 : -25 %
            try:
                self._model = WhisperModel(self.model_name, device=device, compute_type=ctype,
                                           download_root=self.download_root, cpu_threads=threads)
            except Exception as e:
                if device == "cuda":
                    log.warning("Whisper CUDA indisponible (%s), repli sur CPU int8", e)
                    self.active_device = "cpu"
                    self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8",
                                               download_root=self.download_root)
                else:
                    raise
            if self.active_device == "cuda":
                # Préchauffage : la 1re transcription charge cuBLAS/cuDNN (≈14 s ). On la fait ici,
                # au démarrage, sur 1 s de silence, et non sur votre première phrase.
                try:
                    import time
                    t0 = time.monotonic()
                    list(self._model.transcribe(np.zeros(16000, np.float32), language=self.language, beam_size=1)[0])
                    log.info("Whisper prêt sur la carte graphique (préchauffage %.1f s)", time.monotonic() - t0)
                    self._calls = 1
                except Exception as e:
                    log.info("Préchauffage Whisper impossible : %s", e)
        return self._model

    # Le « prompt » de Whisper est lu comme la phrase PRÉCÉDENTE : s'il se termine par « Firmin », Whisper croit
    # que « Firmin » vient d'être dit et l'omet au début de la phrase suivante (bug réel : « Firmin, quelle heure
    # est-il ? » transcrit « Quelle heure est-ce ? », réveil jamais détecté). On donne donc un contexte neutre qui
    # apprend seulement l'orthographe du nom.
    # amorce neutre (vocabulaire métier) ; Whisper la recrache parfois sur du bruit : filtrée dans _drop_hallucinations
    HINT = "Vocabulaire : météo, minuteur, rappel, playlist, volume, navigateur, dossier, écran."

    def _run(self, audio: np.ndarray, hint: str) -> str:
        model = self.load()
        segments, _info = model.transcribe(audio.astype(np.float32), language=self.language,
                                           beam_size=max(self.beam_size, self.gpu_beam_size)
                                           if self.active_device == "cuda" else self.beam_size, vad_filter=False,
                                           condition_on_previous_text=False, initial_prompt=hint,
                                           no_speech_threshold=0.6)
        return " ".join(s.text.strip() for s in segments if s.no_speech_prob < 0.8)

    def transcribe(self, audio: np.ndarray, hint: str | None = None) -> str:
        hint = hint or self.HINT
        import time
        with self._lock:
            self._maybe_back_to_gpu()
            t0 = time.monotonic()
            try:
                text = self._run(audio, hint)
            except Exception as e:
                # Sous Windows, les DLL CUDA 12 (cublas, cudnn) ne sont chargées qu'à la 1re transcription :
                # le GPU est « détecté » mais inutilisable. On bascule définitivement sur le CPU.
                if not _is_cuda_runtime_error(e):
                    raise
                log.warning("Whisper : bibliothèques CUDA absentes (%s). Bascule sur le CPU (int8). "
                            "Pour le GPU : pip install nvidia-cublas-cu12 nvidia-cudnn-cu12", e)
                self.device, self.compute_type, self._model = "cpu", "int8", None
                text = self._run(audio, hint)
            took = time.monotonic() - t0
            self._calls = getattr(self, "_calls", 0) + 1
            # la 1re transcription charge les bibliothèques CUDA (≈14 s mesurées) : ce n'est pas une saturation.
            # Ensuite : plus lent que le temps réel ET > 4 s = carte graphique saturée.
            slow = (self.active_device == "cuda" and self._calls > 1 and took > self.stall_s
                    and took > audio.size / 16000)
            starting = time.monotonic() - self._loaded_at < self.startup_grace_s
            if slow and starting:
                log.info("Whisper : %.0f s sur la carte graphique pendant le démarrage : on y reste", took)
            self._slow = self._slow + 1 if slow and not starting else 0
            if self._slow >= self.stall_strikes:
                # mesuré le 101 s pour une phrase quand le modèle de conversation remplissait la carte
                log.warning("Whisper : %.0f s sur la carte graphique (saturée, %d fois de suite) : je passe sur le "
                            "processeur", took, self._slow)
                self.device, self.compute_type, self._model, self.active_device = "cpu", "int8", None, ""
                self._slow, self._cpu_since = 0, time.monotonic()
        return _drop_hallucinations(text.strip())


    def _maybe_back_to_gpu(self) -> None:
        """Après une saturation passagère, Whisper revient sur la carte graphique dès qu'elle a de la place."""
        import time
        if not self._cpu_since or time.monotonic() - self._cpu_since < self.gpu_retry_s:
            return
        self._cpu_since = time.monotonic()
        free = _free_vram_mib()
        if _cuda_available() and free is not None and free >= self.min_free_vram_mib:
            log.info("Whisper : la carte graphique a de nouveau de la place (%d Mo) : j'y retourne", free)
            self.device, self.compute_type, self._model, self._cpu_since = "auto", "auto", None, 0.0
            self.load()


# Phrases que Whisper « hallucine » classiquement sur du silence/bruit en français
HALLUCINATIONS = {"sous-titres réalisés par la communauté d'amara.org", "merci d'avoir regardé cette vidéo",
                  "sous-titrage st' 501", "sous-titrage société radio-canada", "merci.", "...", "firmin."}


def _drop_hallucinations(text: str) -> str:
    low = text.lower().strip()
    if low in HALLUCINATIONS or "amara.org" in low or "abonnez-vous" in low or "regardé cette vidéo" in low:
        return ""
    # sur du bruit, Whisper recrache la phrase d'amorce (« c'est mon assistant vocal, je lui parle en
    # français ») ou répète la même bribe en boucle
    if "assistant vocal" in low and "français" in low or "parle en français" in low or low.startswith("vocabulaire") or \
            sum(w in low for w in ("minuteur", "rappel", "playlist", "volume", "navigateur", "dossier")) >= 3 or \
            "sous-titres réalisés" in low or "nouvelle vidéo" in low or "abonnez-vous" in low:
        return ""
    words = re.findall(r"\w+", low)
    if len(words) >= 8 and len(set(words)) * 3 <= len(words):
        return ""
    return text


def _is_cuda_runtime_error(e: Exception) -> bool:
    msg = str(e).lower()
    return any(k in msg for k in ("cublas", "cudnn", "cuda", "libcudart"))


def _register_nvidia_dlls() -> None:
    """Rend visibles les DLL des paquets pip nvidia-cublas-cu12 / nvidia-cudnn-cu12 (Windows)."""
    import os
    import sys
    if sys.platform != "win32":
        return
    try:
        import nvidia  # type: ignore
    except ImportError:
        return
    for base in getattr(nvidia, "__path__", []):
        for sub in ("cublas", "cudnn", "cuda_runtime", "cuda_nvrtc"):
            d = os.path.join(base, sub, "bin")
            if os.path.isdir(d):
                os.add_dll_directory(d)
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


def _free_vram_mib() -> int | None:
    import shutil
    import subprocess
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=memory.free", "--format=csv,noheader,nounits"], capture_output=True,
                             text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return int(out.strip().splitlines()[0])
    except Exception:
        return None


def _cuda_available() -> bool:
    try:
        _register_nvidia_dlls()
        import ctranslate2  # type: ignore
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False
