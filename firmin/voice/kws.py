"""Détecteur PERSONNEL du mot « Firmin », appris sur votre voix (aucun modèle à télécharger, CPU, < 10 ms).

Pourquoi : la transcription (Whisper) rate souvent un mot isolé, chuchoté, crié ou dit vite (« Hamsul »…).
Ici on compare directement le SON à une dizaine d'enregistrements de vous disant « Firmin » (fort, doucement,
vite, de loin…), par alignement dynamique (DTW) de coefficients cepstraux normalisés : le volume et le ton
comptent peu, la forme du mot compte.

- `firmin voice wake-enroll` : 10 enregistrements guidés → voices/wake/templates.npz (+ seuil calibré).
- En veille, chaque prise de parole est comparée aux modèles ; « Firmin » est trouvé au début, au milieu
  (« … Firmin, ouvre … ») ou à la fin, et la position de fin sert à isoler la commande qui suit.
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

SR = 16000
WIN, HOP = 400, 160            # 25 ms / 10 ms
N_MELS, N_CEPS = 40, 13


def _mel_filterbank(sr: int = SR, n_fft: int = 512, n_mels: int = N_MELS) -> np.ndarray:
    def hz2mel(f):
        return 2595 * np.log10(1 + f / 700)

    def mel2hz(m):
        return 700 * (10 ** (m / 2595) - 1)
    mels = np.linspace(hz2mel(60), hz2mel(7600), n_mels + 2)
    bins = np.floor((n_fft + 1) * mel2hz(mels) / sr).astype(int)
    fb = np.zeros((n_mels, n_fft // 2 + 1), np.float32)
    for m in range(1, n_mels + 1):
        a, b, c = bins[m - 1], bins[m], bins[m + 1]
        for k in range(a, b):
            fb[m - 1, k] = (k - a) / max(b - a, 1)
        for k in range(b, c):
            fb[m - 1, k] = (c - k) / max(c - b, 1)
    return fb


_FB = _mel_filterbank()
_DCT = np.cos(np.pi / N_MELS * (np.arange(N_MELS) + 0.5)[None, :] * np.arange(N_CEPS)[:, None]).astype(np.float32)
_HANN = np.hanning(WIN).astype(np.float32)


def features(audio: np.ndarray) -> np.ndarray:
    """MFCC (sans c0) + deltas, normalisés par énoncé : insensibles au volume et au micro. (frames, 24)"""
    a = np.asarray(audio, np.float32).reshape(-1)
    if a.size < WIN:
        a = np.pad(a, (0, WIN - a.size))
    r = float(np.sqrt(np.mean(a ** 2)))
    if r > 0:
        a = a * (0.1 / r)                                      # chuchoté ou crié : même niveau
    a = np.append(a[0], a[1:] - 0.97 * a[:-1])
    n = 1 + (a.size - WIN) // HOP
    idx = np.arange(WIN)[None, :] + HOP * np.arange(n)[:, None]
    frames = a[idx] * _HANN
    spec = np.abs(np.fft.rfft(frames, 512)) ** 2
    mel = np.log(spec @ _FB.T + 1e-8)
    ceps = mel @ _DCT.T
    ceps = ceps[:, 1:]                                         # c0 = énergie : ignorée (volume)
    delta = np.gradient(ceps, axis=0)
    f = np.concatenate([ceps, delta], axis=1)
    f = (f - f.mean(0)) / (f.std(0) + 1e-6)
    return f.astype(np.float32)


def trim(audio: np.ndarray, rate: int = SR) -> np.ndarray:
    """Retire le silence autour du mot (énergie relative)."""
    a = np.asarray(audio, np.float32)
    hop = rate // 100
    if a.size < hop * 3:
        return a
    e = np.sqrt(np.convolve(a ** 2, np.ones(hop) / hop, mode="same"))
    thr = max(e.max() * 0.08, float(np.percentile(e, 10)) * 3.0, 1e-4)   # au-dessus du bruit de fond
    on = np.where(e > thr)[0]
    if on.size == 0:
        return a
    s, t = max(on[0] - hop * 5, 0), min(on[-1] + hop * 5, a.size)
    return a[s:t]


def _dist(t: np.ndarray, x: np.ndarray) -> np.ndarray:
    tn = t / (np.linalg.norm(t, axis=1, keepdims=True) + 1e-8)
    xn = x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-8)
    return 1.0 - tn @ xn.T                                     # cosinus : (len_t, len_x)


def subsequence_dtw(t: np.ndarray, x: np.ndarray) -> tuple[float, int]:
    """Meilleur alignement du modèle t n'importe où dans x. Renvoie (coût moyen, trame de fin dans x)."""
    c = _dist(t, x)
    n, m = c.shape
    # pas autorisés : chaque trame du modèle avance, l'entrée avance de 0, 1 ou 2 trames (débit x0,5 à x2+)
    inf = np.float32(np.inf)
    prev = c[0].copy()                                         # début libre n'importe où dans x
    for i in range(1, n):
        p1 = np.concatenate([[inf], prev[:-1]])
        p2 = np.concatenate([[inf, inf], prev[:-2]]) if m > 1 else np.full(m, inf)
        prev = c[i] + np.minimum(np.minimum(prev, p1), p2[:m])
    d = prev[None, :]
    end = int(np.argmin(d[-1]))
    return float(d[-1, end] / n), end


class PersonalWakeWord:
    def __init__(self, voices_dir: Path, sensitivity: float = 1.0):
        self.path = Path(voices_dir) / "wake" / "templates.npz"
        self.templates: list[np.ndarray] = []
        self.threshold = 0.0
        self.sensitivity = sensitivity
        self._mtime = 0.0
        self.reload()

    @property
    def ready(self) -> bool:
        return bool(self.templates)

    def reload(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return
        if mtime == self._mtime:
            return
        self._mtime = mtime
        data = np.load(self.path, allow_pickle=False)
        # « threshold » commence aussi par « t » : seules les clés t00, t01… sont des modèles
        tpl = [data[k] for k in sorted(data.files) if k[:1] == "t" and k[1:].isdigit() and data[k].ndim == 2]
        self.templates, _ = self._clean(tpl, 0.0)
        self.threshold = self._threshold(self.templates) if len(self.templates) >= 3 else float(data["threshold"])

    @staticmethod
    def _threshold(feats: list[np.ndarray]) -> float:
        loo = []
        for k, f in enumerate(feats):
            others = [subsequence_dtw(t, f)[0] for j, t in enumerate(feats) if j != k]
            loo.append(min(others))
        # 80e centile et non le maximum : une seule prise ratée faisait exploser le seuil (0,94 chez vous),
        # et n'importe quelle parole passait pour « Firmin »
        return float(np.percentile(loo, 80) * 1.15 + 0.01)

    def _clean(self, feats: list[np.ndarray], threshold: float) -> tuple[list[np.ndarray], float]:
        """Écarte les prises bien plus longues que les autres (silence ou bruit gardé autour du mot) :
        elles gonflaient le seuil et ne ressemblent à rien en direct. Le seuil est alors recalculé."""
        if len(feats) < 4:
            return feats, threshold or (self._threshold(feats) if len(feats) >= 3 else 0.0)
        med = float(np.median([f.shape[0] for f in feats]))
        keep = [f for f in feats if f.shape[0] <= med * 1.8]
        if len(keep) == len(feats) or len(keep) < 3:
            return feats, threshold
        new = self._threshold(keep)
        log.info("Réveil personnel : %d prise(s) trop longue(s) écartée(s), seuil %.3f -> %.3f",
                 len(feats) - len(keep), threshold, new)
        return keep, new

    def enroll(self, clips: list[np.ndarray]) -> float:
        feats = [features(trim(c)) for c in clips if c.size > SR * 0.2]
        if len(feats) < 3:
            raise ValueError("Il faut au moins 3 enregistrements de « Firmin »")
        # seuil : distance de chaque enregistrement aux AUTRES (votre propre variabilité), avec une marge
        feats, threshold = self._clean(feats, self._threshold(feats))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(self.path, threshold=np.float32(threshold), **{f"t{k:02d}": f for k, f in enumerate(feats)})
        self.templates, self.threshold = feats, threshold
        self._mtime = self.path.stat().st_mtime
        return threshold

    def search(self, audio: np.ndarray, max_s: float = 8.0) -> tuple[bool, float, float]:
        """(trouvé ?, score, instant de fin du mot en secondes). Score < seuil = « Firmin ».

        Les modèles sont des mots SEULS, sans silence autour, normalisés sur eux-mêmes. On compare donc à des
        fenêtres de la même nature : la parole débarrassée de ses silences, puis des fenêtres glissantes
        (~1,6 s) normalisées localement. Sinon le silence ou la commande qui suit faussent la normalisation
        et « Firmin » passait inaperçu une fois sur deux."""
        self.reload()
        if not self.templates or audio.size < SR * 0.25:
            return False, 9.9, 0.0
        a = np.asarray(audio[: int(SR * max_s)], np.float32)
        best = (9.9, 0.0)
        for off, seg in self._windows(a):
            if seg.size < SR * 0.2:
                continue
            x = features(seg)
            scores = sorted((subsequence_dtw(t, x) for t in self.templates), key=lambda r: r[0])
            k = min(2, len(scores))                    # vote sur les 2 meilleurs : robuste à une prise ratée
            score = float(np.mean([s for s, _ in scores[:k]]))
            if score < best[0]:
                best = (score, (off + scores[0][1] * HOP + WIN) / SR)
        score, end_s = best
        return score <= self.threshold * self.sensitivity, score, end_s

    @staticmethod
    def _windows(a: np.ndarray):
        """(décalage en échantillons, extrait) : parole entière sans silences, puis fenêtres de 1,6 s."""
        hop = SR // 100
        e = np.sqrt(np.convolve(a ** 2, np.ones(hop) / hop, mode="same")) if a.size > hop * 3 else a
        thr = max(float(e.max()) * 0.08, float(np.percentile(e, 10)) * 3.0, 1e-4)
        on = np.where(e > thr)[0]
        s0, s1 = (max(int(on[0]) - hop * 5, 0), min(int(on[-1]) + hop * 5, a.size)) if on.size else (0, a.size)
        yield s0, a[s0:s1]
        win, step = int(SR * 1.6), int(SR * 0.4)
        if s1 - s0 > win + step // 2:
            for st in range(s0, s1 - win // 2, step):
                yield st, a[st: st + win]
