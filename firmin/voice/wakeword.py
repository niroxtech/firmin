"""Mot d'activation configurable : l'énoncé est transcrit par Whisper puis on cherche le mot (tolérant aux variantes).
Aucun entraînement requis, fonctionne avec n'importe quel mot. Réveil acoustique personnel : voir kws.py."""
from __future__ import annotations

import re
import unicodedata

VARIANTS = {   # façons dont Whisper écrit le mot par défaut
    "firmin": ["firmin", "firmins", "firmain", "firmains", "firmine", "firmun", "firmin's", "fermin", "fir min"],
}


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFD", text.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9' ]+", " ", t)


def _distance(a: str, b: str) -> int:
    """Distance d'édition (Levenshtein)."""
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _after_words(transcript: str, n: int) -> str:
    """Texte original après les n premiers mots, comptés comme dans _norm (« Dis-moi » = 2 mots)."""
    end = 0
    for tok in re.finditer(r"[\w']+", transcript):
        if n <= 0:
            break
        n -= len(_norm(tok.group()).split())
        end = tok.end()
    return transcript[end:].lstrip(" ,.!?;:-…")


class TextWakeWord:
    def __init__(self, word: str = "firmin"):
        self.word = _norm(word).strip()
        variants = VARIANTS.get(self.word, [self.word])
        alt = "|".join(re.escape(v) for v in variants)
        # « Hey Firmin » transcrit par Whisper : hey, hé, ey, eh, et, aïe… parfois collé (« héfirmin », « eyfirmin »)
        self.pattern = re.compile(r"\b(?:(?:h?e[yh]?|h?ay|aie|ai|et|ok|dis|oh|yo)[ ']?)?(" + alt + r")\b")

    def _fuzzy(self, norm: str) -> int | None:
        """Repli tolérant : un des 3 premiers mots ressemble au mot d'activation (« virmin », « firmint »…).
        Renvoie le nombre de mots à retirer (mot d'activation inclus), ou None."""
        words = norm.split()
        target = self.word.replace(" ", "")
        for k, w in enumerate(words[:3]):
            for cand in (w, w[1:] if len(w) > 4 else w, w[2:] if len(w) > 5 else w):  # « hefirmin », « eyfirmin »
                # mot court : une seule erreur tolérée, sinon des mots courants réveilleraient l'assistant
                limit = 1 if len(target) <= 7 else len(target) // 3
                if len(cand) >= 4 and _distance(cand, target) <= limit:
                    return k + 1
        return None

    def match(self, transcript: str) -> tuple[bool, str]:
        """Renvoie (détecté, commande restante après le mot d'activation)."""
        norm = _norm(transcript)
        m = self.pattern.search(norm)
        if not m:
            n = self._fuzzy(norm)
            if n is None:
                return False, ""
            return True, _after_words(transcript, n)
        # « Comme de par hasard. Firmin. » : le mot peut venir APRÈS une autre phrase collée dans le même
        # enregistrement. On prend alors la DERNIÈRE occurrence exacte, et la commande qui la suit.
        if len(norm[:m.start()].split()) > 2:
            # nouvelle phrase qui commence par « Firmin » (après . ! ?), ou « … Firmin » tout à la fin
            parts = re.split(r"(?<=[.!?…])\s+", transcript.strip())
            for k in range(1, len(parts)):
                hit, rest = self.match(" ".join(parts[k:]))
                if hit:
                    return True, rest
            last = list(self.pattern.finditer(norm))[-1]
            if not norm[last.end():].strip():
                return True, ""
            return False, ""
        return True, _after_words(transcript, len(norm[:m.end()].split()))
