"""Préparation du texte pour la synthèse vocale et découpage en phrases pour une diffusion rapide."""
from __future__ import annotations

import re

_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002700-\U000027BF\U0001F000-\U0001F2FF☀-⛿⬀-⯿]")


_UNITS = ["zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf", "dix", "onze", "douze",
          "treize", "quatorze", "quinze", "seize"]
_TENS = {2: "vingt", 3: "trente", 4: "quarante", 5: "cinquante", 6: "soixante"}


def _below_100(n: int) -> str:
    if n <= 16:
        return _UNITS[n]
    if n < 20:
        return "dix-" + _UNITS[n - 10]
    t, u = divmod(n, 10)
    if t in (7, 9):                                   # soixante-dix…, quatre-vingt-dix…
        base = "soixante" if t == 7 else "quatre-vingt"
        rest = n - (60 if t == 7 else 80)
        return base + ("-et-onze" if rest == 11 and t == 7 else "-" + _below_100(rest))
    if t == 8:
        return "quatre-vingts" if u == 0 else "quatre-vingt-" + _UNITS[u]
    return _TENS[t] + ("" if u == 0 else "-et-un" if u == 1 else "-" + _UNITS[u])


def number_fr(n: int) -> str:
    """Entier en toutes lettres (français de France). Les voix de synthèse lisent mal les chiffres."""
    if n < 0:
        return "moins " + number_fr(-n)
    if n < 100:
        return _below_100(n)
    if n < 1000:
        c, r = divmod(n, 100)
        head = "cent" if c == 1 else _UNITS[c] + (" cents" if r == 0 else " cent")
        return head if r == 0 else head + " " + _below_100(r)
    for size, word in ((10 ** 9, "milliard"), (10 ** 6, "million"), (1000, "mille")):
        if n >= size:
            q, r = divmod(n, size)
            if word == "mille":
                head = "mille" if q == 1 else number_fr(q) + " mille"
            else:
                head = number_fr(q) + " " + word + ("s" if q > 1 else "")
            return head if r == 0 else head + " " + number_fr(r)
    return str(n)


def _num(m: re.Match) -> str:
    sign = "-" if m.group(1) else ""
    whole, dec = m.group(2).replace(" ", "").replace("\u202f", ""), m.group(3)
    words = number_fr(int(sign + whole)) if len(whole) <= 12 else m.group(0)
    if dec:
        dec = dec.rstrip("0") or ""
        if dec:
            words += " virgule " + (" ".join(_UNITS[int(c)] for c in dec) if dec.startswith("0") or len(dec) > 2
                                    else number_fr(int(dec)))
    return words


def speak_numbers(t: str) -> str:
    """Chiffres, unités et symboles → mots : « -3,5 °C, vent 12 km/h, 40 % » → « moins trois virgule cinq
    degrés, vent douze kilomètres-heure, quarante pour cent »."""
    t = re.sub(r"(\d{1,2})\s?h\s?(\d{2})\b", lambda m: f"{number_fr(int(m.group(1)))} heure"
               + ("s" if int(m.group(1)) > 1 else "") + f" {number_fr(int(m.group(2)))}", t)
    t = re.sub(r"(\d{1,2})\s?h\b", lambda m: f"{number_fr(int(m.group(1)))} heure"
               + ("s" if int(m.group(1)) > 1 else ""), t)
    t = re.sub(r"\b1er\b", "premier", t)
    t = re.sub(r"\b1re\b", "première", t)
    t = re.sub(r"\s?°\s?C\b|\s?°", " degrés", t)
    t = re.sub(r"\s?km\s?/\s?h\b", " kilomètres-heure", t)
    t = re.sub(r"\s?km\b", " kilomètres", t)
    t = re.sub(r"\s?mm\b", " millimètres", t)
    t = re.sub(r"\s?%", " pour cent", t)
    t = re.sub(r"\s?€", " euros", t)
    # nombres : signe moins seulement en début ou après un espace / une parenthèse (pas « 2-3 »)
    t = re.sub(r"(?:(?<=^)|(?<=[\s(]))?(?:(?<![\w-])(-|−))?(\d{1,3}(?:[ \u202f]\d{3})+|\d+)(?:[,.](\d+))?", _num, t)
    t = re.sub(r"\bun degrés\b", "un degré", t)
    t = re.sub(r"\b(zéro|un) (kilomètres|euros|millimètres)", lambda m: m.group(1) + " " + m.group(2)[:-1], t)
    return t


def clean_for_speech(text: str) -> str:
    t = re.sub(r"```.*?```", " (bloc de code affiché à l'écran) ", text, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)          # liens markdown
    t = re.sub(r"https?://\S+", "", t)                        # URL nues
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)        # titres
    t = re.sub(r"^\s*[-*•]\s+", "", t, flags=re.M)             # puces
    t = re.sub(r"^\s*\|.*\|\s*$", "", t, flags=re.M)           # tableaux
    t = re.sub(r"[*_~>]+", "", t)
    t = _EMOJI.sub("", t)
    t = t.replace("Firmin", "Firmin").replace("&", " et ")
    t = re.sub(r"\(([^()]*)\)", r", \1,", t)                   # parenthèses : lues comme une incise
    t = speak_numbers(t)
    t = re.sub(r"\s+([,.])", r"\1", t)
    t = re.sub(r",\s*([,.])", r"\1", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


class SentenceChunker:
    """Accumule des jetons et renvoie des phrases complètes dès qu'elles sont disponibles.

    Une fin de phrase est une ponctuation forte suivie d'un blanc (évite de couper « 3.5 » ou « www.x.fr »).
    Les fragments trop courts sont regroupés avec la phrase suivante pour un débit naturel.
    """

    BOUNDARY = re.compile(r"[.!?…:;](?=\s)|\n\n")
    SOFT = re.compile(r",(?=\s)")   # 1re phrase seulement : on démarre la voix dès une virgule après ~35 caractères

    def __init__(self, min_chars: int = 12, first_soft_chars: int = 35):
        self.buf = ""
        self.min_chars = min_chars
        self.first_soft_chars = first_soft_chars
        self.emitted = 0

    def feed(self, token: str) -> list[str]:
        self.buf += token
        out = []
        while True:
            cut = None
            for m in self.BOUNDARY.finditer(self.buf):
                if len(self.buf[:m.end()].strip()) >= self.min_chars:
                    cut = m.end()
                    break
            if cut is None and self.emitted == 0 and not out and self.first_soft_chars:
                for m in self.SOFT.finditer(self.buf):
                    if len(self.buf[:m.end()].strip()) >= self.first_soft_chars:
                        cut = m.end()
                        break
            if cut is None:
                break
            sentence = self.buf[:cut].strip()
            self.buf = self.buf[cut:].lstrip()
            if sentence:
                out.append(sentence)
        self.emitted += len(out)
        return out

    def flush(self) -> list[str]:
        rest = self.buf.strip()
        self.buf = ""
        return [rest] if rest else []
