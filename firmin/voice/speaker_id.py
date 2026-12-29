"""Reconnaissance du locuteur : Firmin ne réagit qu'à la voix de son propriétaire.

- Modèle ECAPA-TDNN de SpeechBrain (Apache-2.0, ~80 Mo, téléchargé une fois, tourne sur CPU en ~50 ms).
- `firmin voice enroll` enregistre quelques phrases et calcule une « empreinte vocale » (moyenne des embeddings),
  stockée localement dans voices/speaker/owner.npy. Rien ne quitte le PC.
- En service : chaque phrase entendue et chaque interruption sont comparées à l'empreinte (similarité cosinus) ;
  sous le seuil, Firmin ignore (télé, autre personne, bruit).
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

MODEL = "speechbrain/spkrec-ecapa-voxceleb"


def speaker_dir(voices_dir: Path) -> Path:
    return Path(voices_dir) / "speaker"


class SpeakerVerifier:
    def __init__(self, voices_dir: Path, threshold: float = 0.35, rate: int = 16000):
        self.dir = speaker_dir(voices_dir)
        self.profile_path = self.dir / "owner.npy"
        self.threshold = threshold
        self.rate = rate
        self._model = None
        self._lock = threading.Lock()
        self.samples_path = self.dir / "owner_samples.npy"
        self.profile: np.ndarray | None = None
        self.samples: np.ndarray | None = None       # une empreinte par phrase (près, loin, voix fatiguée…)
        self._mtime = 0.0
        self.reload()
        self.self_profile: np.ndarray | None = None   # empreinte de la voix de Firmin (sa propre voix dans le micro)

    def set_self_voice(self, audio: np.ndarray) -> None:
        """Mémorise la voix de synthèse de Firmin : un son qui lui ressemble plus qu'à vous est ignoré."""
        try:
            self.self_profile = self.embed(audio)
        except Exception as e:
            log.warning("Empreinte de la voix de Firmin impossible : %s", e)

    def reload(self) -> None:
        """Relit l'empreinte si elle a changé (nouvel enregistrement pendant que Firmin tourne)."""
        try:
            mtime = self.profile_path.stat().st_mtime
        except OSError:
            return
        if mtime == self._mtime:
            return
        self._mtime = mtime
        self.profile = np.load(self.profile_path)
        self.samples = np.load(self.samples_path) if self.samples_path.exists() else None
        n_path = self.dir / "owner_enrolled.txt"
        if self.samples is not None:
            n = int(n_path.read_text()) if n_path.exists() else 6   # 6 phrases à l'enregistrement
            self.enrolled_n = min(n, len(self.samples))
            if not n_path.exists() and len(self.samples) > n:
                # versions précédentes : l'apprentissage a pu retenir d'autres voix (vidéo…) → on repart des
                # seules phrases enregistrées
                self.samples = self.samples[:n]
                self._update_profile()
                try:
                    self._save()
                    n_path.write_text(str(n))
                except OSError:
                    pass

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if self.samples is not None:
            np.save(self.samples_path, self.samples)
        np.save(self.profile_path, self.profile)
        self._mtime = self.profile_path.stat().st_mtime

    @property
    def enrolled(self) -> bool:
        return self.profile is not None

    def _load(self):
        if self._model is None:
            try:
                from speechbrain.inference.speaker import EncoderClassifier  # type: ignore
            except ImportError:  # speechbrain < 1.0
                from speechbrain.pretrained import EncoderClassifier  # type: ignore
            kwargs = {"source": MODEL, "savedir": str(self.dir / "ecapa"), "run_opts": {"device": "cpu"}}
            try:  # Windows : copier plutôt que créer des liens symboliques (interdits sans mode développeur)
                from speechbrain.utils.fetching import LocalStrategy  # type: ignore
                kwargs["local_strategy"] = LocalStrategy.COPY
            except Exception:
                pass
            try:
                self._model = EncoderClassifier.from_hparams(**kwargs)
            except TypeError:
                kwargs.pop("local_strategy", None)
                self._model = EncoderClassifier.from_hparams(**kwargs)
        return self._model

    def embed(self, audio: np.ndarray) -> np.ndarray:
        import torch  # type: ignore
        audio = np.asarray(audio, np.float32)
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if 0.0 < peak < 0.5:                       # voix lointaine : même niveau qu'à l'enregistrement
            audio = audio * min(0.7 / peak, 10.0)
        with self._lock:
            model = self._load()
            with torch.no_grad():
                e = model.encode_batch(torch.from_numpy(np.asarray(audio, np.float32)).unsqueeze(0))
        v = e.reshape(-1).cpu().numpy().astype(np.float32)
        return v / (np.linalg.norm(v) + 1e-9)

    def enroll(self, clips: list[np.ndarray]) -> np.ndarray:
        embs = [self.embed(c) for c in clips if c.size >= self.rate]
        if not embs:
            raise ValueError("Enregistrements trop courts")
        self.samples = np.stack(embs).astype(np.float32)
        self.enrolled_n = len(embs)
        self._update_profile()
        self._save()
        (self.dir / "owner_enrolled.txt").write_text(str(self.enrolled_n))
        return self.profile

    def _update_profile(self) -> None:
        prof = np.mean(self.samples, axis=0)
        self.profile = (prof / (np.linalg.norm(prof) + 1e-9)).astype(np.float32)

    def score_embedding(self, e: np.ndarray) -> float:
        """Ressemblance avec VOUS : la meilleure entre la moyenne et chacune de vos phrases (tolérant :
        il suffit de ressembler à une de vos façons de parler, de près ou de loin)."""
        best = float(np.dot(e, self.profile))
        if self.samples is not None and len(self.samples):
            best = max(best, float(np.max(self.samples @ e)))
        return best

    def score(self, audio: np.ndarray) -> float:
        if self.profile is None:
            return 1.0
        return self.score_embedding(self.embed(audio))

    def adapt(self, audio: np.ndarray, max_samples: int = 40) -> None:
        """Apprend au fil de l'usage : une commande clairement de vous enrichit l'empreinte."""
        if self.profile is None or audio.size < self.rate:
            return
        try:
            e = self.embed(audio)
        except Exception:
            return
        sc = self.score_embedding(e)
        if sc < max(self.threshold + 0.3, 0.6):    # pas TRÈS sûr que ce soit vous : on n'apprend pas
            return
        base = self.samples if self.samples is not None else self.profile[None, :]
        if len(base) and float(np.max(base @ e)) > 0.9:   # déjà connu : inutile
            return
        enrolled_n = min(len(base), getattr(self, "enrolled_n", 6))
        self.samples = np.concatenate([base[:enrolled_n], base[enrolled_n:][-(max_samples - enrolled_n - 1):],
                                       e[None, :]]).astype(np.float32)
        self._update_profile()
        try:
            self._save()
        except OSError:
            pass
        log.info("Empreinte vocale enrichie (%d échantillons, score %.2f)", len(self.samples), sc)

    def is_owner(self, audio: np.ndarray, min_s: float = 0.6) -> tuple[bool, float]:
        """(c'est le propriétaire ?, score). Trop court pour juger → accepté (évite de rater « Firmin ! »).
        Un son plus proche de la voix de Firmin que de la vôtre est refusé (il s'entend lui-même)."""
        self.reload()
        if self.profile is None or audio.size < int(self.rate * min_s):
            return True, 1.0
        try:
            e = self.embed(audio)
        except Exception as ex:  # modèle indisponible : on ne bloque pas l'utilisateur
            log.warning("Vérification de la voix impossible : %s", ex)
            return True, 1.0
        sc = self.score_embedding(e)
        if self.self_profile is not None:
            own = float(np.dot(e, self.self_profile))
            if own >= 0.5 and own > sc + 0.1:   # nettement plus proche de SA voix que de la vôtre
                log.info("Sa propre voix reconnue (%.2f) : ignorée", own)
                return False, sc
        return sc >= self.threshold, sc
