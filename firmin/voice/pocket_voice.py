"""Voix rapide : Pocket TTS (Kyutai, ~100 M de paramètres, plus rapide que le temps réel sur CPU).

Elle reprend le timbre de la voix choisie avec `firmin voice design` (fichier `voices/qwen/firmin_ref.wav`, une voix
inventée par Qwen3-TTS : aucune personne réelle n'est copiée). Qwen3-TTS donne la voix ; Pocket TTS la fait parler
vite. Modèle français `french` ; l'état de la voix est mis en cache (`voices/pocket/firmin.safetensors`).
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np

from .tts import TTSEngine

log = logging.getLogger(__name__)


class PocketTTS(TTSEngine):
    sample_rate = 24000

    def __init__(self, voices_dir: Path, language: str = "french", reference: str | None = None,
                 device: str = "cpu", threads: int = 0):
        self.voices_dir = Path(voices_dir)
        self.language = language
        self.reference = Path(reference) if reference else self.voices_dir / "qwen" / "firmin_ref.wav"
        self.cache = self.voices_dir / "pocket" / f"firmin_{language}.safetensors"
        self.device = device
        self.threads = threads
        self._model = None
        self._state = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        return self.reference.exists() or self.cache.exists()

    def load(self):
        if self._model is None:
            import torch  # type: ignore
            from pocket_tts import TTSModel  # type: ignore
            import os
            # 3 fils : à 8 ils s'attendent les uns les autres dès que le PC est chargé (mesuré le 30 s pour 7 s de son)
            torch.set_num_threads(self.threads or max(2, min(3, (os.cpu_count() or 4) // 2)))
            try:
                model = TTSModel.load_model(language=self.language)
            except Exception as e:
                msg = str(e).lower()
                if any(k in msg for k in ("gated", "401", "403", "access", "authenticat", "token")):
                    raise RuntimeError(
                        "Le modèle Pocket TTS demande d'accepter ses conditions (gratuit) : connectez-vous sur "
                        "huggingface.co, acceptez-les sur la page kyutai/pocket-tts, puis lancez "
                        "« .venv\\Scripts\\hf auth login » avec un jeton en lecture. Voir docs/VOIX.md.") from e
                raise
            if self.device != "cpu":
                model.to(self.device)
            # cache lié au CONTENU de la voix choisie (pas à la date du fichier : une copie peut garder
            # l'ancienne date, et l'ancienne voix restait utilisée après « voice design --pick »)
            if self.reference.exists():
                import hashlib
                digest = hashlib.sha1(self.reference.read_bytes()).hexdigest()[:10]
                self.cache = self.cache.with_name(f"firmin_{self.language}_{digest}.safetensors")
            if self.cache.exists():
                log.info("Voix : %s", self.cache.name)
                self._state = model.get_state_for_audio_prompt(str(self.cache))
            else:
                if not self.reference.exists():
                    raise FileNotFoundError("Aucune voix de référence : lancez « firmin voice design » puis « --pick N »")
                log.info("Préparation de la voix rapide à partir de %s…", self.reference)
                self._state = model.get_state_for_audio_prompt(str(self.reference))
                try:
                    from pocket_tts import export_model_state  # type: ignore
                    self.cache.parent.mkdir(parents=True, exist_ok=True)
                    export_model_state(self._state, str(self.cache))
                except Exception as e:  # le cache n'est qu'une optimisation
                    log.debug("Cache de voix non écrit : %s", e)
            self.sample_rate = int(model.sample_rate)
            self._model = model
        return self._model

    def synthesize(self, text: str) -> np.ndarray:
        if not text.strip():
            return np.zeros(0, np.float32)
        with self._lock:
            model = self.load()
            audio = model.generate_audio(self._state, text)
        if hasattr(audio, "detach"):
            audio = audio.detach().cpu().numpy()
        return np.asarray(audio, dtype=np.float32).reshape(-1)

    def stream(self, text: str):
        """Morceaux d'audio (float32) au fil de la génération : le 1er arrive en ~0,2 s."""
        if not text.strip():
            return
        with self._lock:
            model = self.load()
            for chunk in model.generate_audio_stream(self._state, text):
                if hasattr(chunk, "detach"):
                    chunk = chunk.detach().cpu().numpy()
                yield np.asarray(chunk, dtype=np.float32).reshape(-1)

    def name(self) -> str:
        return f"pocket-tts:{self.language}"
