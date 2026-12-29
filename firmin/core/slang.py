"""Langage familier, argot, SMS, verlan : on traduit en français standard AVANT de chercher une réponse directe
(musique, météo, heure…). Le texte d'origine reste celui envoyé au modèle et enregistré."""
from __future__ import annotations

import re

# mot (ou expression) familier → équivalent standard ; frontières de mots, insensible à la casse
SLANG = {
    r"wesh|wsh|yo|frérot|frero|fréro|gros|mon reuf|reuf|le sang|mon pote|bro": "",
    r"stp|steup|svp|stoplé|stplé": "s'il te plaît",
    r"vzy|vasy|vas y|vazy|go": "vas-y",
    r"jpp": "j'en peux plus", r"jsp|chais pas|chépa|jsais pas|j'sais pas": "je sais pas",
    r"tkt|t'inquiète": "ne t'inquiète pas", r"pk|pq|pourquoi faire": "pourquoi", r"cb|combien de temps": "combien",
    r"auj|ajd|aujd": "aujourd'hui", r"dm1|dem1|dmain": "demain", r"tt|tout le temps": "tout",
    r"qd|qnd|kan|kand": "quand", r"koi|quoi de neuf|kwa": "quoi", r"c|ces|c'est": "c'est",
    r"slt|cc|coucou|bjr|wesh alors": "bonjour", r"bsr": "bonsoir", r"mrc|mrci|merki|thx|merci bien": "merci",
    r"zik|zic|son|sons|musik|muzik": "musique", r"morcif|track|tracks|titre": "morceau",
    r"chelou|chelous": "bizarre", r"ouf": "fou", r"relou|relous": "lourd", r"vénère|vener": "énervé",
    r"kiffe|kif|kiff": "aime", r"grave": "très", r"trop": "très", r"mdr|ptdr|lol|xd": "",
    r"bail|délire": "truc", r"taf|taff|boulot|job": "travail", r"taffer|bosser|charbonner": "travailler",
    r"go|on y va": "vas-y", r"meuf": "femme", r"keum|mec": "homme", r"thune|tunes|oseille|maille": "argent",
    r"téma|tema": "regarde", r"askip": "à ce qu'il paraît", r"ntm|fdp|pute|putain|ptn|merde|bordel": "",
    r"ça dit quoi|ça dit qwa|bien ou bien": "comment ça va", r"t'es là|t la|t'es la": "tu es là",
    r"la météo|la meteo|le temps|la mto|mto": "la météo", r"il caille|ça caille": "il fait froid",
    r"baisse le son|baisse un peu le son|moins fort": "baisse le volume", r"monte le son|plus fort": "monte le volume",
    # Whisper entend souvent « couple / coupé / coup la musique » pour « coupe la musique »
    r"couple la musique|coupé la musique|coup la musique|couples la musique|couple le son": "stop la musique",
    r"zappe|skip|next": "suivant", r"coupe|chut|ferme-la|tais-toi": "stop",
}
# expressions de plusieurs mots d'abord (« baisse le son » avant « son » → « musique »)
_RULES = [(re.compile(r"(?<![\w'])(?:" + k + r")(?![\w'])", re.I), v)
          for k, v in sorted(SLANG.items(), key=lambda kv: -max(len(x) for x in kv[0].split("|")))]


WORDS = {
         # « Qu'elle t'en fait-il demain ? » pour « Quel temps fait-il demain ? »
         r"qu'elle t'en|quelle t'en|quel t'en|qu'elle temps|quelle temps|qu'el temps|kel temps|quel tant|qu'elle tant":
             "quel temps",
         r"t'en fait-il|tant fait-il|temps fait il": "temps fait-il"}
_WORDS = [(re.compile(r"(?<![\w'])(?:" + k + r")(?![\w'])", re.I), v) for k, v in WORDS.items()]


def normalize(text: str) -> str:
    """« wesh firmin mets du son stp » → « firmin mets du musique s'il te plaît »."""
    out = text
    for rx, repl in _WORDS:
        out = rx.sub(repl, out)
    for rx, repl in _RULES:
        out = rx.sub(repl, out)
    out = re.sub(r"\bdu musique\b", "de la musique", out, flags=re.I)
    out = re.sub(r"\s{2,}", " ", out).strip(" ,")
    return out or text
