"""Voix « naturelle » : Qwen3-TTS (Apache-2.0), 100 % locale sur GPU NVIDIA.

Principe (recommandé par l'éditeur, « Voice Design then Clone ») :
1. `firmin voice design` : le modèle VoiceDesign (1,7 B) fabrique plusieurs voix candidates à partir d'une simple
   description (« homme, grave, posé, majordome, français natif ») ; vous écoutez et choisissez.
   Aucune voix réelle n'est copiée : la voix est inventée à partir du texte de description.
2. La voix choisie est enregistrée comme référence (`voices/qwen/firmin_ref.wav`), puis le modèle Base (0,6 B,
   plus léger) la réutilise pour chaque phrase.

Nécessite : `pip install -e .[qwen]` et PyTorch CUDA (voir docs/VOIX.md). Sans GPU, c'est trop lent pour converser.
"""
from __future__ import annotations

import logging
import shutil
import threading
from pathlib import Path

import numpy as np

from .tts import TTSEngine

log = logging.getLogger(__name__)

DESIGN_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"
BASE_MODEL = "Qwen/Qwen3-TTS-12Hz-0.6B-Base"

REF_TEXT = ("Bonsoir Monsieur. Tous les systèmes sont opérationnels. J'ai pris la liberté de vérifier votre agenda : "
            "vous avez deux rendez-vous demain matin, et la météo annonce un peu de pluie.")

# Descriptions de voix (en anglais : c'est la langue où le modèle suit le mieux les consignes de timbre)
CANDIDATES = [
    ("majordome", "Male voice, about 45 years old, deep baritone, calm and composed, refined butler-like diction, "
                  "subtle dry wit, native French speaker with no foreign accent, smooth natural pacing."),
    ("chaleureux", "Male voice, about 50 years old, warm low voice, measured and elegant, discreet and reassuring "
                   "like a high-end personal assistant, native Parisian French, natural intonation."),
    ("precis", "Male voice, about 40 years old, clear baritone, precise and confident, slightly ironic, "
               "sophisticated AI assistant, native French speaker, natural and fluid delivery."),
]

# Ambiance « IA de majordome élégante » (voix inventées, aucune voix d'acteur copiée), numérotées 4 à 6
CANDIDATES_IA = [
    ("velours", "Male voice, about 50 years old, deep velvety baritone, very calm and precise articulation, "
                "distinguished butler composure, faint dry irony, elegant artificial-intelligence assistant, "
                "native French speaker, slow and perfectly controlled pacing."),
    ("flegme", "Male voice, mature, low and smooth timbre, impeccable diction, unflappable phlegmatic composure, "
               "polite with a hint of sarcasm, sophisticated home AI, native French, crisp consonants, measured pauses."),
    ("cristal", "Male voice, around 45, rich resonant low voice, slightly airy and refined, poised and articulate, "
                "gentle wit, high-tech assistant speaking to his employer, native French, calm and confident."),
]
STYLES = {"majordome": (1, CANDIDATES), "ia": (4, CANDIDATES_IA)}


def qwen_dir(voices_dir: Path) -> Path:
    return Path(voices_dir) / "qwen"


def _load(model_id: str, device: str):
    import torch  # type: ignore
    from qwen_tts import Qwen3TTSModel  # type: ignore
    if device.startswith("cuda") and not torch.cuda.is_available():
        raise RuntimeError("PyTorch ne voit pas de GPU CUDA (installez la version CUDA de PyTorch, voir docs/VOIX.md)")
    dtype = torch.bfloat16 if device.startswith("cuda") else torch.float32
    # « sdpa » : intégré à PyTorch, fonctionne sous Windows (flash-attn n'y est pas disponible facilement)
    return Qwen3TTSModel.from_pretrained(model_id, device_map=device, dtype=dtype, attn_implementation="sdpa")


def design_candidates(voices_dir: Path, device: str = "cuda:0", model_id: str = DESIGN_MODEL,
                      style: str = "majordome") -> list[Path]:
    """Génère une voix candidate par description. Renvoie les chemins des WAV."""
    first, candidates = STYLES.get(style, STYLES["majordome"])
    import soundfile as sf  # type: ignore
    out = qwen_dir(voices_dir) / "candidats"
    out.mkdir(parents=True, exist_ok=True)
    model = _load(model_id, device)
    paths = []
    for i, (name, instruct) in enumerate(candidates, first):
        log.info("Création de la voix %d (%s)…", i, name)
        wavs, sr = model.generate_voice_design(text=REF_TEXT, language="French", instruct=instruct)
        p = out / f"{i}_{name}.wav"
        sf.write(str(p), np.asarray(wavs[0], dtype=np.float32), sr)
        paths.append(p)
    _free(model)
    return paths


def pick_candidate(voices_dir: Path, number: int) -> Path:
    cands = sorted((qwen_dir(voices_dir) / "candidats").glob(f"{number}_*.wav"))
    if not cands:
        raise FileNotFoundError(f"Pas de voix candidate n°{number} : lancez d'abord « firmin voice design »")
    ref = qwen_dir(voices_dir) / "firmin_ref.wav"
    shutil.copyfile(cands[0], ref)
    (qwen_dir(voices_dir) / "firmin_ref.txt").write_text(REF_TEXT, encoding="utf-8")
    return ref


def _free(model) -> None:
    del model
    try:
        import gc

        import torch  # type: ignore
        gc.collect()
        torch.cuda.empty_cache()
    except Exception:
        pass


class QwenTTS(TTSEngine):
    """Synthèse avec la voix de référence choisie (modèle Base, clonage de SA propre voix inventée)."""
    sample_rate = 24000

    def __init__(self, voices_dir: Path, device: str = "cuda:0", model_id: str = BASE_MODEL):
        self.dir = qwen_dir(voices_dir)
        self.device = device
        self.model_id = model_id
        self._model = None
        self._prompt = None
        self._lock = threading.Lock()

    @property
    def ref_wav(self) -> Path:
        return self.dir / "firmin_ref.wav"

    def available(self) -> bool:
        return self.ref_wav.exists()

    def load(self):
        if self._model is None:
            if not self.ref_wav.exists():
                raise FileNotFoundError("Aucune voix choisie : lancez « firmin voice design » puis « --pick N »")
            self._model = _load(self.model_id, self.device)
            ref_txt = self.dir / "firmin_ref.txt"
            ref_text = ref_txt.read_text(encoding="utf-8") if ref_txt.exists() else REF_TEXT
            self._prompt = self._model.create_voice_clone_prompt(ref_audio=str(self.ref_wav), ref_text=ref_text)
        return self._model

    def synthesize(self, text: str) -> np.ndarray:
        if not text.strip():
            return np.zeros(0, np.float32)
        with self._lock:
            model = self.load()
            wavs, sr = model.generate_voice_clone(text=text, language="French", voice_clone_prompt=self._prompt)
        self.sample_rate = int(sr)
        return np.asarray(wavs[0], dtype=np.float32)

    def name(self) -> str:
        return "qwen3-tts:firmin"
