"""Synthèse vocale locale.

- Kokoro (défaut) : voix masculine britannique (« bm_george ») qui lit le français avec la phonétique française :
  on obtient un français avec accent britannique. Modèle Apache-2.0 (~90 Mo en int8), tourne sur CPU.
- Piper : voix neuronale hors ligne, rapide sur CPU. Voix masculine française « fr_FR-tom-medium ».
- SAPI (Windows) : voix système (ex. « Paul ») sans téléchargement, en secours.
- Null : silencieux (tests, mode texte).

Voir docs/VOIX.md pour le choix et le réglage de la voix.
"""
from __future__ import annotations

import logging
import threading
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"


def piper_voice_url(voice: str) -> tuple[str, str]:
    lang_region, name, quality = voice.split("-", 2)
    lang = lang_region.split("_")[0]
    base = f"{PIPER_BASE}/{lang}/{lang_region}/{name}/{quality}/{voice}"
    return base + ".onnx", base + ".onnx.json"


def download_piper_voice(voice: str, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    model, cfg = piper_voice_url(voice)
    out = dest / f"{voice}.onnx"
    for url, path in ((model, out), (cfg, dest / f"{voice}.onnx.json")):
        if not path.exists():
            log.info("Téléchargement de la voix %s…", url)
            tmp = path.with_suffix(path.suffix + ".part")
            urllib.request.urlretrieve(url, tmp)  # noqa: S310 (URL fixe Hugging Face)
            tmp.replace(path)
    return out


KOKORO_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
KOKORO_FILES = ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")


def download_kokoro(dest: Path) -> tuple[Path, Path]:
    dest.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in KOKORO_FILES:
        path = dest / name
        if not path.exists():
            log.info("Téléchargement de la voix Kokoro %s…", name)
            tmp = path.with_suffix(path.suffix + ".part")
            urllib.request.urlretrieve(f"{KOKORO_BASE}/{name}", tmp)  # noqa: S310 (URL fixe GitHub)
            tmp.replace(path)
        paths.append(path)
    return paths[0], paths[1]


class TTSEngine:
    sample_rate = 22050

    def synthesize(self, text: str) -> np.ndarray:  # float32 mono [-1, 1]
        raise NotImplementedError

    def name(self) -> str:
        return self.__class__.__name__


class NullTTS(TTSEngine):
    def synthesize(self, text: str) -> np.ndarray:
        return np.zeros(0, dtype=np.float32)


class PiperTTS(TTSEngine):
    def __init__(self, voice: str, voices_dir: Path, length_scale: float = 1.0, auto_download: bool = True):
        self.voice_name = voice
        self.voices_dir = Path(voices_dir)
        self.length_scale = length_scale
        self.auto_download = auto_download
        self._voice = None
        self._lock = threading.Lock()

    def load(self):
        if self._voice is None:
            try:
                from piper_tts import PiperVoice  # type: ignore  # piper-tts >= 1.4
            except ImportError:
                from piper import PiperVoice  # type: ignore
            path = self.voices_dir / f"{self.voice_name}.onnx"
            if not path.exists():
                if not self.auto_download:
                    raise FileNotFoundError(f"Voix Piper absente : {path}. Lancez : firmin voice download")
                path = download_piper_voice(self.voice_name, self.voices_dir)
            self._voice = PiperVoice.load(str(path))
            self.sample_rate = self._voice.config.sample_rate
        return self._voice

    def synthesize(self, text: str) -> np.ndarray:
        with self._lock:
            voice = self.load()
            try:
                from piper_tts import SynthesisConfig  # type: ignore
            except ImportError:
                from piper import SynthesisConfig  # type: ignore
            cfg = SynthesisConfig(length_scale=self.length_scale)
            chunks = [c.audio_float_array for c in voice.synthesize(text, cfg)]
        return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, np.float32)

    def name(self) -> str:
        return f"piper:{self.voice_name}"


class SapiTTS(TTSEngine):
    """Voix Windows via SAPI5 (pyttsx3). Rend dans un WAV temporaire pour pouvoir l'interrompre."""

    def __init__(self, voice_hint: str = "Paul", rate: int = 180):
        self.voice_hint = voice_hint
        self.rate = rate

    def synthesize(self, text: str) -> np.ndarray:
        import tempfile
        import wave
        import pyttsx3  # type: ignore
        try:  # SAPI (COM) doit être initialisé dans chaque thread
            import pythoncom  # type: ignore
            pythoncom.CoInitialize()
        except ImportError:
            pass
        engine = pyttsx3.init()
        for v in engine.getProperty("voices"):
            if self.voice_hint.lower() in (v.name or "").lower():
                engine.setProperty("voice", v.id)
                break
        engine.setProperty("rate", self.rate)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "out.wav"
            engine.save_to_file(text, str(path))
            engine.runAndWait()
            with wave.open(str(path)) as w:
                self.sample_rate = w.getframerate()
                raw = w.readframes(w.getnframes())
                data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                if w.getnchannels() > 1:
                    data = data.reshape(-1, w.getnchannels()).mean(axis=1)
        return data

    def name(self) -> str:
        return f"sapi:{self.voice_hint}"


class KokoroTTS(TTSEngine):
    """Kokoro-82M via kokoro-onnx. `lang="fr-fr"` + voix britannique = français avec accent britannique."""
    sample_rate = 24000

    def __init__(self, voice: str, voices_dir: Path, lang: str = "fr-fr", speed: float = 1.0,
                 auto_download: bool = True):
        self.voice_name, self.lang, self.speed = voice, lang, speed
        self.voices_dir = Path(voices_dir) / "kokoro"
        self.auto_download = auto_download
        self._k = None
        self._lock = threading.Lock()

    def load(self):
        if self._k is None:
            from kokoro_onnx import Kokoro  # type: ignore
            model, voices = (self.voices_dir / n for n in KOKORO_FILES)
            if not (model.exists() and voices.exists()):
                if not self.auto_download:
                    raise FileNotFoundError(f"Voix Kokoro absente dans {self.voices_dir}. Lancez : firmin voice download")
                model, voices = download_kokoro(self.voices_dir)
            self._k = Kokoro(str(model), str(voices))
        return self._k

    def synthesize(self, text: str) -> np.ndarray:
        if not text.strip():
            return np.zeros(0, np.float32)
        with self._lock:
            audio, sr = self.load().create(text, voice=self.voice_name, speed=self.speed, lang=self.lang)
        self.sample_rate = sr
        return np.asarray(audio, dtype=np.float32)

    def name(self) -> str:
        return f"kokoro:{self.voice_name}:{self.lang}"


class FallbackTTS(TTSEngine):
    """Essaie la voix principale ; si elle échoue (modèle absent, conditions non acceptées…), bascule une fois
    pour toutes sur la voix de secours, pour que Firmin ne devienne jamais muet."""

    def __init__(self, primary: TTSEngine, make_fallback):
        self.primary, self.make_fallback = primary, make_fallback
        self.active = primary
        self.failed_reason = ""

    @property
    def sample_rate(self):  # type: ignore[override]
        return self.active.sample_rate

    def synthesize(self, text: str) -> np.ndarray:
        try:
            return self.active.synthesize(text)
        except Exception as e:
            if self.active is not self.primary:
                raise
            self.failed_reason = str(e)
            log.error("Voix %s indisponible (%s) : bascule sur la voix de secours", self.primary.name(), e)
            self.active = self.make_fallback()
            return self.active.synthesize(text)

    @property
    def can_stream(self) -> bool:
        return hasattr(self.active, "stream")

    def stream(self, text: str):
        """Diffusion par morceaux ; en cas d'échec AVANT le 1er morceau, bascule sur la voix de secours."""
        if not hasattr(self.active, "stream"):
            yield self.synthesize(text)
            return
        started = False
        try:
            for chunk in self.active.stream(text):
                started = True
                yield chunk
        except Exception as e:
            if started or self.active is not self.primary:
                raise
            self.failed_reason = str(e)
            log.error("Voix %s indisponible (%s) : bascule sur la voix de secours", self.primary.name(), e)
            self.active = self.make_fallback()
            yield self.active.synthesize(text)

    def name(self) -> str:
        return self.active.name()

    def __getattr__(self, item):
        return getattr(self.primary, item)


def build_tts(settings) -> TTSEngine:
    cfg = settings.section("voice").get("tts", {})
    engine = cfg.get("engine", "piper")
    if engine == "pocket":
        try:
            import pocket_tts  # type: ignore  # noqa: F401

            from .pocket_voice import PocketTTS
            pt = PocketTTS(settings.voices_dir, cfg.get("pocket_language", "french"),
                           cfg.get("pocket_reference") or None, cfg.get("pocket_device", "cpu"))
            if pt.available():
                return FallbackTTS(pt, lambda: _fallback_engine(settings))
            log.warning("Voix rapide : aucune voix choisie (firmin voice design) : repli sur %s",
                        cfg.get("fallback", "piper"))
        except ImportError:
            log.warning("pocket-tts non installé (pip install -e .[voice]) : repli sur %s", cfg.get("fallback", "piper"))
        engine = cfg.get("fallback", "piper")
    if engine == "qwen":
        try:
            import qwen_tts  # type: ignore  # noqa: F401

            from .qwen_voice import QwenTTS
            q = QwenTTS(settings.voices_dir, cfg.get("qwen_device", "cuda:0"),
                        cfg.get("qwen_model", "Qwen/Qwen3-TTS-12Hz-0.6B-Base"))
            if q.available():
                return q
            log.warning("Voix Qwen pas encore choisie (firmin voice design) : repli sur %s", cfg.get("fallback", "piper"))
        except ImportError:
            log.warning("qwen-tts non installé (pip install -e .[qwen]) : repli sur %s", cfg.get("fallback", "piper"))
        engine = cfg.get("fallback", "piper")
    if engine == "kokoro":
        try:
            import kokoro_onnx  # type: ignore  # noqa: F401
            return KokoroTTS(cfg.get("kokoro_voice", "bm_george"), settings.voices_dir,
                             cfg.get("kokoro_lang", "fr-fr"), cfg.get("speed", 1.0))
        except ImportError:
            log.warning("kokoro-onnx non installé (pip install -e .[voice]) : repli sur Piper")
            engine = "piper"
    if engine == "piper":
        return PiperTTS(cfg.get("piper_voice", "fr_FR-tom-medium"), settings.voices_dir, cfg.get("length_scale", 1.0))
    if engine == "sapi":
        return SapiTTS(cfg.get("sapi_voice", "Paul"))
    return NullTTS()


def _fallback_engine(settings) -> TTSEngine:
    cfg = dict(settings.section("voice").get("tts", {}))
    fb = cfg.get("fallback", "piper")
    if fb == "sapi":
        return SapiTTS(cfg.get("sapi_voice", "Paul"))
    if fb == "none":
        return NullTTS()
    return PiperTTS(cfg.get("piper_voice", "fr_FR-tom-medium"), settings.voices_dir, cfg.get("length_scale", 1.0))
