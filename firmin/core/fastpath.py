"""Réponses instantanées, sans passer par le modèle de langage.

Les questions les plus fréquentes (météo, heure, date) ont une réponse déterministe : on la donne directement
(quelques millisecondes grâce au cache météo), au lieu de laisser le modèle annoncer « je vais vérifier »,
appeler l'outil, puis reformuler (plusieurs secondes). Tout le reste passe par le modèle comme avant.
L'appel d'outil reste journalisé (audit) comme n'importe quel autre.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import threading
import time

log = logging.getLogger(__name__)

WEATHER = re.compile(r"\b(m[ée]t[ée]o|quel temps|le temps (qu'il|qui) fait|temps fait[- ]il|fait[- ]il (froid|chaud|beau)|"
                     r"il fait (froid|chaud|beau) (dehors|aujourd'hui|demain)|va[- ]t[- ]il pleuvoir|il va pleuvoir|"
                     r"(il )?pleut|pluie|neiger?|neige|parapluie|temp[ée]rature (dehors|ext[ée]rieure|qu'il fait))\b", re.I)
NOT_WEATHER = re.compile(r"\b(processeur|cpu|gpu|carte graphique|disque|pc|ordinateur|four|frigo|bain)\b", re.I)
CITY = re.compile(r"\b(?:à|a|sur|pour|vers|au|en)\s+([A-ZÀ-Ý][\w'\-]+(?:[ \-](?:[A-ZÀ-Ý][\w'\-]+|sur|en|la|le|les|de|du|\d{5})\b)*)")
TIME = re.compile(r"(quel+e?s?\s+heure|l'heure qu'il est|il est quel+e?s?\s+heure|\bl'heure\b\s*\??$|donne[- ]moi l'heure)", re.I)
WORK = re.compile(r"^\W*(?:(?:hey|hé|ey)\W+)?(?:firmin\W+)?(?:tu peux\s+|peux-tu\s+)?(?:travaille[rz]?|bosse[rz]?|taffe[rz]?|code[rz]?|"
                  r"occupe[- ]toi|demande à claude(?: code)?)\s+(?:sur|de|du)\s+(?:le\s+)?(?:projet\s+)?"
                  r"(?P<project>[\w\-]+)\W*(?:et|pour|:|,)?\s*(?P<task>.+)$", re.I)
READ_ONLY = re.compile(r"^\s*(explique|analyse|audite|fais un audit|regarde|résume|dis-moi|lis|relis|vérifie)", re.I)
WAKE_PREFIX = (r"^\W*(?:(?:hey|hé|ey)\W+)?(?:firmin\W+)?(?:(?:est-ce que )?tu peux\s+|peux-tu\s+|tu pourrais\s+|"
               r"pourrais-tu\s+|je veux\s+(?:que tu\s+)?|vas-y\s+)?")
MUSIC = re.compile(r"\b(mets?|mettes?|mettre|lance[rz]?|joue[rz]?|passe[rz]?|envoie[rz]?)\b(?:[\s\-']+\w+){0,4}?"
                   r"[\s\-']+(musique|chansons?|playlist|spotify|zik|morceaux?)\b(?P<rest>.*)$", re.I)
OPEN = re.compile(WAKE_PREFIX + r"(?:ouvre|lance|démarre|demarre)[sz]?(?:[\s-]+moi)?\s+"
                  r"(?:(?:l'application|l'appli|l'app|mon|ma|mes|le|la|les|l')\s*)*"
                  r"(?P<app>[\w\-\. ]{2,30}?)\s*(?:,?\s*(?:s'il te pla[iî]t|s'il vous pla[iî]t|stp|svp|merci|please))?"
                  r"\s*[.!?]?$", re.I)
REMEMBER = re.compile(WAKE_PREFIX + r"(?:retiens|souviens-toi|rappelle-toi|note|mémorise|memorise|enregistre|garde en tête)"
                      r"\s+(?:bien\s+)?(?:que|qu'|ça\s*:|:)?\s*(?P<fact>.{4,})$", re.I)
NOTED = ["C'est noté, Monsieur.", "Bien noté.", "Entendu, je m'en souviendrai."]
MEDIA = [(re.compile(r"\b(baisse|diminue|moins fort)\b.*\b(volume|son)\b|\bmoins fort\b", re.I), "volume_down"),
         (re.compile(r"\b(monte|augmente|plus fort)\b.*\b(volume|son)\b|\bplus fort\b", re.I), "volume_up"),
         (re.compile(r"\b(coupe le son|mets? en sourdine)\b", re.I), "mute"),
         (re.compile(r"\b(musique|chanson|morceau|titre) suivante?\b|\bsuivant(e)?\b$|\bpasse (à la|la) suivante\b", re.I), "next"),
         (re.compile(r"\b(précédente?|reviens? en arrière)\b", re.I), "previous"),
         (re.compile(r"\b(mets? (la musique )?(en )?pause|pause|reprends? la musique)\b", re.I), "play_pause")]
# « coupe / arrête / stop / pause / éteins la musique », « mets la musique en pause », « tais-toi la musique »
STOP_MUSIC = re.compile(r"(?i)\b(coupe[rz]?|arr[êe]te[rz]?|stoppe?[rz]?|stop|[ée]teins?|tais[- ]toi|pause|mets?\s+en\s+pause)\b"
                        r"(?:[\s\-']+\w+){0,3}?[\s\-']+(la\s+|le\s+son\s+de\s+la\s+|ta\s+|cette\s+)?"
                        r"(musique|zik|spotify|chanson|morceau|playlist)\b|\b(musique|spotify)\s+(en\s+)?pause\b|"
                        r"^\s*(stop|pause)\s*[.!]?$")
# « ma playlist travail » même sans verbe reconnu (« mets » est souvent entendu « mais », « même », « met »…)
PLAYLIST_ANY = re.compile(r"(?i)(?:\b(?:ma|la|mes|sur ma|de ma)|(?<!\w)[àa])\s+playlists?\s+(?P<pl>[\w'’\- ]{2,40}?)"
                          r"\s*(?:sur spotify|s'il te pla[iî]t|stp|svp|merci)?\s*[.!?]*$")
LIKE_SONG = re.compile(r"(?i)^\s*(like|lik[ée]|j'aime|mets? un like|ajoute (le|ce) (titre|morceau|son) (aux|à mes) "
                       r"(titres? )?(lik[ée]s|favoris|j'aime))\b(?!.*\bplaylist\b)")
ADD_TO_PL = re.compile(r"(?i)\bajoute[rz]?\s+(ce|le|cette)\s+(titre|morceau|son|chanson|musique)\s+(à|a|dans)\s+"
                       r"(ma\s+|la\s+)?playlist\s+(?P<pl>.+?)\s*[.!?]?$")
DATE = re.compile(r"\b(quel jour|quelle date|on est le combien|la date d'aujourd'hui|on est quel)\b", re.I)

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
        "novembre", "décembre"]


def local_now(settings) -> dt.datetime:
    """Heure locale du fuseau réglé (Europe/Paris par défaut), sinon celle de Windows."""
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo(settings.get("assistant.timezone", "Europe/Paris"))).replace(tzinfo=None)
    except Exception:
        return dt.datetime.now()


def _heure(now: dt.datetime) -> str:
    if now.minute == 0:
        return f"Il est {now.hour} heure{'s' if now.hour > 1 else ''} pile."
    return f"Il est {now.hour} heure{'s' if now.hour > 1 else ''} {now.minute}."


def _date(now: dt.datetime) -> str:
    jour = "1er" if now.day == 1 else str(now.day)
    return f"Nous sommes le {JOURS[now.weekday()]} {jour} {MOIS[now.month - 1]} {now.year}."


def _city(text: str) -> str:
    m = CITY.search(text)
    if not m:
        return ""
    city = m.group(1).strip(" ?!.,")
    if city.lower() in ("firmin", "demain", "aujourd'hui") or city.lower().split()[0] in JOURS_FR:
        return ""
    return city


JOURS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
PARTS = {"matin": (6, 12), "après-midi": (12, 18), "soir": (18, 24), "nuit": (21, 24)}


def weather_day(text: str, today: dt.date | None = None) -> tuple[int, str, str]:
    """(jours à partir d'aujourd'hui, moment de la journée, libellé) : « demain soir » → (1, "soir", "demain soir")."""
    today = today or dt.date.today()
    low = (text or "").lower().replace("apres", "après").replace("après demain", "après-demain") \
        .replace("après midi", "après-midi").replace("week end", "week-end").replace("weekend", "week-end")
    k, label = 0, ""
    m = re.search(r"\bdans (\d+|un|deux|trois|quatre) jours?\b", low)
    if "après-demain" in low:
        k, label = 2, "après-demain"
    elif re.search(r"\bdemain\b", low):
        k, label = 1, "demain"
    elif m:
        k = {"un": 1, "deux": 2, "trois": 3, "quatre": 4}.get(m.group(1)) or int(m.group(1))
        label = f"dans {k} jours"
    elif "week-end" in low:
        k = (5 - today.weekday()) % 7
        label = "ce week-end" if k else "aujourd'hui"
    else:
        for i, j in enumerate(JOURS_FR):
            if re.search(rf"\b{j}\b", low):
                k = (i - today.weekday()) % 7
                label = j if k else "aujourd'hui"
                break
    part = next((p for p in ("après-midi", "matin", "soir", "nuit") if re.search(rf"\b{p}\b", low)), "")
    if re.search(r"\bce soir\b", low) and not label:
        k = 0
    if part:
        label = (label or ("ce" if k == 0 else "")) + " " + part if label or k == 0 else part
        label = label.replace("aujourd'hui ", "ce ").replace("ce après-midi", "cet après-midi").strip()
    return k, part, label


def _day_hours(out: dict, k: int, part: str = "") -> list[int]:
    """Indices des heures du jour k (et du moment demandé) dans la prévision heure par heure."""
    h = out.get("heures") or {}
    day = (dt.date.today() + dt.timedelta(days=k)).isoformat()
    lo, hi = PARTS.get(part, (0, 24))
    return [i for i, t in enumerate(h.get("time") or []) if t[:10] == day and lo <= int(t[11:13]) < hi]


def day_summary(out: dict, k: int, part: str = "") -> dict | None:
    """Le jour (ou le moment) demandé : min, max, ressenti, pluie, vent, ciel."""
    from ..tools.weather import WMO, _r
    d, h = out.get("previsions") or {}, out.get("heures") or {}
    if k >= len(d.get("time") or []):
        return None
    try:
        r = {"desc": WMO.get(d["weather_code"][k], "temps variable"), "min": _r(d["temperature_2m_min"][k]),
             "max": _r(d["temperature_2m_max"][k]), "code": d["weather_code"][k],
             "rain": (d.get("precipitation_probability_max") or [None] * 9)[k],
             "wind": _r((d.get("wind_speed_10m_max") or [0] * 9)[k] or 0),
             "feel_min": _r((d.get("apparent_temperature_min") or d["temperature_2m_min"])[k]),
             "feel_max": _r((d.get("apparent_temperature_max") or d["temperature_2m_max"])[k])}
    except (KeyError, IndexError, TypeError):
        return None
    idx = _day_hours(out, k, part) if part else []
    if idx:
        temps = [h["temperature_2m"][i] for i in idx if h["temperature_2m"][i] is not None]
        probs = [h.get("precipitation_probability", [None] * 999)[i] or 0 for i in idx]
        codes = [h.get("weather_code", [None] * 999)[i] for i in idx]
        feels = [x for x in (h.get("apparent_temperature") or [None] * 999)[idx[0]:idx[-1] + 1] if x is not None]
        winds = [x for x in (h.get("wind_speed_10m") or [None] * 999)[idx[0]:idx[-1] + 1] if x is not None]
        if temps:
            r.update(min=_r(min(temps)), max=_r(max(temps)), rain=max(probs) if probs else r["rain"])
            if feels:
                r.update(feel_min=_r(min(feels)), feel_max=_r(max(feels)))
            if winds:
                r["wind"] = _r(max(winds))
            main = max(set(c for c in codes if c is not None), key=codes.count, default=None)
            if main is not None:
                r.update(desc=WMO.get(main, r["desc"]), code=main)
    return r


def weather_reply(out: dict, text: str) -> str:
    """Réponse courte et naturelle : maintenant + aujourd'hui, ou seulement le jour demandé."""
    phrases = out.get("phrases") or [out.get("resume", "")]
    k, part, label = weather_day(text)
    if k or part:
        s = day_summary(out, k, part)
        if s is None:
            return (f"Je n'ai pas encore la prévision pour {label} : elle va jusqu'à "
                    f"{len((out.get('previsions') or {}).get('time') or [])} jours.")
        when = label[:1].upper() + label[1:] if label else "Aujourd'hui"
        rep = f"{when} à {out.get('ville')}, {s['desc']}, entre {s['min']} et {s['max']} degrés"
        if (s["feel_min"], s["feel_max"]) != (s["min"], s["max"]):
            rep += f", ressenti {s['feel_min']}" + (f" à {s['feel_max']}" if s["feel_max"] != s["feel_min"] else "")
        if s["rain"] is not None:
            rep += f", {s['rain']} % de risque de pluie"
        if s["wind"] and s["wind"] >= 20:
            rep += f", vent jusqu'à {s['wind']} km/h"
        return rep + "."
    cur, daily = out.get("actuel") or {}, out.get("previsions") or {}
    if "temperature_2m" not in cur:
        return " ".join(phrases[:2])
    from ..tools.weather import WMO, _r
    reply = f"{_r(cur['temperature_2m'])} degrés à {out.get('ville')}, {WMO.get(cur.get('weather_code'), 'temps variable')}."
    try:
        lo, hi = _r(daily["temperature_2m_min"][0]), _r(daily["temperature_2m_max"][0])
        reply += f" Entre {lo} et {hi} aujourd'hui"
        pp = (daily.get("precipitation_probability_max") or [None])[0]
        reply += f", {pp} % de risque de pluie." if pp is not None and pp >= 30 else "."
    except (KeyError, IndexError, TypeError):
        pass
    return reply


SHOW = re.compile(r"(?i)\b(affich|montr)(e|es|ez|er|erais|erait|eriez)?\b|\bà l'écran\b|\bsur l'écran\b")


def weather_icon(code) -> str:
    """Code météo WMO → pictogramme de l'écran : sun, partly, cloud, fog, rain, snow, storm."""
    try:
        c = int(code)
    except (TypeError, ValueError):
        return "cloud"
    return ("sun" if c <= 1 else "partly" if c == 2 else "cloud" if c == 3 else "fog" if c in (45, 48)
            else "snow" if c in (71, 73, 75, 77, 85, 86) else "storm" if c >= 95 else "rain")


def weather_card(out: dict, text: str) -> dict | None:
    """Fenêtre météo : la ville, la température en grand, le ciel (du jour demandé)."""
    from ..tools.weather import WMO, _r
    city = str(out.get("ville") or "").split(",")[0]
    cur, daily = out.get("actuel") or {}, out.get("previsions") or {}
    k, part, label = weather_day(text)
    try:
        if k or part:
            s = day_summary(out, k, part)
            if s is None:
                return None
            return {"title": f"{city} · {label}", "value": f"{s['min']}° / {s['max']}°",
                    "detail": s["desc"].capitalize(), "icon": weather_icon(s["code"]), "day": k, "part": part}
        return {"title": city, "value": f"{_r(cur['temperature_2m'])}°",
                "detail": WMO.get(cur.get("weather_code"), "").capitalize(),
                "icon": weather_icon(cur.get("weather_code"))}
    except (KeyError, IndexError, TypeError):
        return None


OK = ["Très bien, Monsieur.", "Bien, Monsieur.", "Tout de suite, Monsieur.", "C'est fait, Monsieur."]
_ok_n = [0]


def ok() -> str:
    """Confirmation de majordome, variée, sans répéter l'action demandée."""
    _ok_n[0] = (_ok_n[0] + 1) % len(OK)
    return OK[_ok_n[0]]


MEDIA_ONLY = re.compile(r"\b(musique|volume|son)\b", re.I)


def _spotify_running() -> bool:
    try:
        import psutil
        return any((p.info.get("name") or "").lower() == "spotify.exe" for p in psutil.process_iter(["name"]))
    except Exception:
        return False


from ..tools.base import ToolResult  # noqa: E402


def _plnorm(t: str) -> str:
    """Nom de playlist comparable : minuscules, sans accents ni emoji, lettres « stylées » ramenées (CHΛLET → chalet)."""
    import unicodedata
    t = (t or "").translate(str.maketrans("ΛΔΣΞΠΩΑΒΕΗΙΚΜΝΟΡΤΥΧλ∆", "adeepwabehikmnoptyxaa"))
    t = "".join(c for c in unicodedata.normalize("NFKD", t.lower()) if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^\w\s]|_", " ", t).split())


def _phon(t: str) -> str:
    """Clé phonétique grossière (français) : « mixe », « mixte », « Mick », « mic » → proches de « mix »."""
    t = re.sub(r"[^a-z]", "", t)
    for a, b in (("ph", "f"), ("qu", "k"), ("ck", "k"), ("x", "ks"), ("c", "k"), ("q", "k"), ("y", "i"), ("w", "v"),
                 ("eau", "o"), ("au", "o"), ("ai", "e"), ("ei", "e"), ("h", "")):
        t = t.replace(a, b)
    t = re.sub(r"(.)\1+", r"\1", t)
    return re.sub(r"(?<=.{2})(es|e|s|t|x)$", "", t)


def _match_playlist(wanted: str, playlists: list[dict]) -> dict | None:
    """Playlist dont le nom ressemble le plus à ce qui a été dit (« ma playlist chill » → « Chill 🌙 »,
    « travaille » → « Travail »)."""
    import difflib
    w = _plnorm(wanted)
    w = re.sub(r"\b(ma|mon|mes|la|le|les|de|du|des|playlists?|musique|sur|spotify|stp|s'il te pla[iî]t|svp)\b", " ", w)
    w = " ".join(w.split())
    if len(w) < 2:
        return None
    best, score = None, 0.0
    for p in playlists:
        name = _plnorm(p.get("name", ""))
        if not name:
            continue
        if w == name:
            return p                                    # nom exact d'une de vos playlists : prioritaire
        s = 0.9 if (len(w) >= 3 and (w in name or name in w)) else max(
            difflib.SequenceMatcher(None, w, name).ratio(),
            difflib.SequenceMatcher(None, _phon(w), _phon(name)).ratio() - 0.05)
        if s > score:
            best, score = p, s
    return best if score >= 0.72 else None


def _playlist_request(m, sv, ctx):
    """« mets ma playlist X » : lance la playlist via Spotify (si connecté) ; l'écran plonge dans cet écosystème."""
    rest = (m.group("rest") or "").strip()
    if not rest:
        return None
    try:
        from ..tools import spotify
        sp = spotify.get(sv.settings)
        if not sp.connected:
            return None
        found = _match_playlist(rest, sp.playlists())
    except Exception as e:                     # réseau, jeton expiré… : comportement habituel
        log.warning("Playlists Spotify indisponibles : %s", e)
        return None
    if not found:
        return None
    args = {"action": "play", "playlist": found["name"]}
    if sp.play(found["uri"]):
        sv.audit.record("assistant", "spotify_play", tool="media_control", args=args, decision="auto", outcome="ok")
        return ok(), {"name": "media_control", "args": args, "status": "ok", "approval_id": None}
    # aucun lecteur actif : on ouvre l'appli puis on relance la playlist quand elle est prête
    res = sv.tools.execute("open_app", {"name": "spotify"}, ctx)
    if not res.ok:
        return None
    t = threading.Timer(float(sv.settings.get("assistant.music_autoplay_s", 6)), lambda: sp.play(found["uri"]))
    t.daemon = True
    t.start()
    return ok(), {"name": "media_control", "args": args, "status": "ok", "approval_id": None}


def _spotify_ready(sv):
    """Spotify relié (outil « spotify » branché et jeton présent) : on le pilote directement."""
    if "spotify" not in getattr(sv.tools, "tools", {}):
        return None
    try:
        from ..tools import spotify
        sp = spotify.get(sv.settings)
        return sp if sp.connected else None
    except Exception:
        return None


def _spotify_direct(action: str, sv, ctx, query: str = ""):
    """Musique par l'API Spotify. Pas de lecteur ouvert : on ouvre l'appli et la lecture suit."""
    from ..tools.spotify import NO_DEVICE_MSG
    args = {"action": action, **({"query": query} if query else {})}
    res = sv.tools.execute("spotify", args, ctx)
    if res.ok:
        msg = (res.output or {}).get("message", "") if isinstance(res.output, dict) else ""
        reply = msg if msg and (action in ("like", "add_to_playlist", "liked") or (action == "play" and query)) else ok()
        return reply, {"name": "spotify", "args": args, "status": "ok", "approval_id": None}
    if res.error != NO_DEVICE_MSG or action not in ("play", "resume"):
        return res.error or "Spotify ne répond pas.", {"name": "spotify", "args": args, "status": res.status}
    opened = sv.tools.execute("open_app", {"name": "spotify"}, ctx)
    if not opened.ok:
        return NO_DEVICE_MSG, {"name": "spotify", "args": args, "status": "error"}
    t = threading.Timer(float(sv.settings.get("assistant.music_autoplay_s", 6)),
                        lambda: sv.tools.execute("spotify", args, ctx))
    t.daemon = True
    t.start()
    return "J'ouvre Spotify, la musique démarre dans un instant.", {"name": "spotify", "args": args, "status": "ok"}


LOCK = re.compile(r"(?i)^\s*(verrouille|bloque)[sz]?\b.*\b(pc|ordi|ordinateur|session|écran)\b")
SHOT = re.compile(r"(?i)\b(capture d'?écran|screen(shot)?|capture l'?écran|prends? une capture)\b")
DESKTOP = re.compile(r"(?i)\b(affiche|montre|retourne sur|va sur)\b.*\bbureau\b|\b(réduis|cache) tout\b")
SETTINGS_RX = re.compile(r"(?i)^\s*(ouvre|affiche|va dans|montre)[sz]?\s+(les |mes )?(paramètres|réglages)\s*(de |du |des |d')?\s*(?P<page>.*)$")
TIMER = re.compile(r"(?i)\b(minuteur|timer|chrono|rappelle[- ]moi|préviens[- ]moi)\b.*?\b(?P<n>\d+|une?|deux|trois|cinq|dix|quinze|vingt|trente)\s*"
                   r"(?P<u>min(ute)?s?|sec(onde)?s?|h(eure)?s?)\b(?P<rest>.*)$")
_NUM = {"un": 1, "une": 1, "deux": 2, "trois": 3, "cinq": 5, "dix": 10, "quinze": 15, "vingt": 20, "trente": 30}


# Whisper coupe souvent « playlist » : « appelé liste », « l'appelais liste », « à play liste », « plé liste »…
PLAYLIST_HEARD = re.compile(r"(?i)\b(?:(?:ma|la|à|a|me|mes|l'|m')\s*)?(?:app?el(?:é|e|ée|ais|ait|er)|pl[eéèa]y?|play)"
                            r"\s*-?\s*listes?\b")


def fix_playlist_word(text: str) -> str:
    return PLAYLIST_HEARD.sub("ma playlist", text)


CLOSE_CARDS = re.compile(r"(?i)^\W*(?:firmin\W+)?(?:ferme|enl[eè]ve|retire|cache|vire|efface|supprime)[- ]?(?:moi\s+)?"
                         r"(?:la|le|les|ce|ces|cette|tes|toutes? les)?\s*(?:fen[êe]tres?|pop[- ]?ups?|cartes?|panneaux?|"
                         r"affichages?|[çc]a|tout)\b(?:\s*(?:de|d'?|du|sur|à)\s*(?:l'?\s*)?(?:[ée]cran|firmin)\b)?\W*$")


def _close_cards_request(text, sv, ctx):
    """« Ferme les fenêtres », « enlève le popup » : l'écran de Firmin se vide (musique et minuteurs restent)."""
    if not CLOSE_CARDS.match(text):
        return None
    sv.events.emit("clear_cards")
    return "C'est fait.", {"name": "fermer_fenetres", "args": {}, "status": "ok", "approval_id": None, "all": []}


def _pc_request(text, sv, ctx):
    """Commandes du PC qui n'ont pas besoin du modèle : verrouiller, capture, bureau, paramètres, minuteur."""
    def run(name, args, reply=None):
        res = sv.tools.execute(name, args, ctx)
        if res.status == "needs_approval":
            return None
        return (reply or ok()) if res.ok else "Je n'ai pas pu le faire.", _call([(name, args, res)])
    if LOCK.search(text):
        return run("power", {"action": "lock"})
    if SHOT.search(text):
        return run("screenshot", {"open_it": "non"}, "C'est fait, Monsieur. Elle est dans Images, Firmin.")
    if DESKTOP.search(text):
        return run("window_action", {"name": "", "action": "minimize_all"})
    m = SETTINGS_RX.match(text)
    if m:
        return run("open_settings", {"page": m.group("page").strip(" .?!")})
    m = TIMER.search(text)
    if m:
        n = m.group("n").lower()
        n = int(n) if n.isdigit() else _NUM.get(n, 1)
        u = m.group("u").lower()
        mins = n * 60 if u.startswith("h") else n if u.startswith("m") else n / 60
        label = re.sub(r"(?i)^\s*(pour|de|d'|que|qu')\s*", "", m.group("rest") or "").strip(" .?!")
        unit = "heure" if u.startswith("h") else "minute" if u.startswith("m") else "seconde"
        return run("set_timer", {"minutes": mins, "label": label},
                   f"Très bien, Monsieur. Dans {n} {unit}{'s' if n > 1 else ''}.")
    return None


def _call(actions) -> dict:
    name, args, res = actions[-1]
    return {"name": name, "args": args, "status": res.status, "approval_id": res.approval_id,
            "all": [{"name": n, "args": a, "status": r.status} for n, a, r in actions]}


def answer(text: str, ctx, now: dt.datetime | None = None) -> tuple[str, dict] | None:
    """(réponse, appel d'outil) si la question a une réponse immédiate, sinon None."""
    sv = ctx.services
    if not sv.settings.get("assistant.fast_answers", True):
        return None
    now = now or local_now(sv.settings)
    from .slang import normalize
    text = fix_playlist_word(normalize(text))   # argot, SMS, verlan → français standard ; « appelé liste » → playlist
    m = WORK.match(text)
    if m and len(m.group("task").strip()) >= 4:
        from ..tools.claude_code import resolve_project
        found = resolve_project(sv.settings, m.group("project"))
        if found:
            task = m.group("task").strip().rstrip(".")
            args = {"project": found[0], "task": task[0].upper() + task[1:],
                    "mode": "lecture" if READ_ONLY.match(task) else "modification"}
            res = sv.tools.execute("work_on_project", args, ctx)
            call = {"name": "work_on_project", "args": args, "status": res.status, "approval_id": res.approval_id}
            if res.status == "needs_approval":
                what = "analyser sans rien modifier" if args["mode"] == "lecture" else "travailler"
                return (f"Je demande à Claude Code de {what} sur {found[0]} : {args['task']}. Je lance ?", call)
            if res.ok:
                return res.output.get("message", "C'est lancé."), call
            return f"Impossible : {res.error}", call
    if len(text) > 140:
        return None
    m = REMEMBER.match(text)
    if m and not re.match(r"(?i)\s*(?:un |le |la |l')?(?:rendez|rdv|rappel)", m.group("fact")):
        fact = m.group("fact").strip().rstrip(".!")
        fact = fact[0].upper() + fact[1:]
        args = {"content": fact, "kind": "fact"}
        res = sv.tools.execute("remember", args, ctx)
        reply = NOTED[len(fact) % len(NOTED)] if res.ok else "Je n'ai pas pu le retenir."
        return reply, _call([("remember", args, res)])
    pc = _close_cards_request(text, sv, ctx) or _pc_request(text, sv, ctx)
    if pc:
        return pc
    actions = []
    sp = _spotify_ready(sv)
    if STOP_MUSIC.search(text) and not re.search(r"(?i)\b(reprends?|relance|remets?)\b", text):
        if sp:
            return _spotify_direct("pause", sv, ctx)
        res = sv.tools.execute("media_control", {"action": "pause"}, ctx)
        return (ok() if res.ok else "Je n'ai pas pu arrêter la musique."), _call([("media_control", {"action": "pause"}, res)])
    if sp:
        mm = ADD_TO_PL.search(text)
        if mm:
            return _spotify_direct("add_to_playlist", sv, ctx, mm.group("pl").strip(" .!?"))
        if LIKE_SONG.search(text):
            return _spotify_direct("like", sv, ctx)
    m = MUSIC.search(text)
    if sp and not m:
        pm = PLAYLIST_ANY.search(text)
        if pm and not re.search(r"(?i)\b(ajoute|affiche|montre|liste|quelles?)\b", text):
            log.info("Playlist demandée sans verbe reconnu : « %s »", pm.group("pl"))
            return _spotify_direct("play", sv, ctx, "ma playlist " + pm.group("pl").strip())
    if m and sp:
        rest = re.sub(r"(?i)\b(s'il te pla[iî]t|stp|svp|merci|sur spotify)\b", " ", m.group("rest") or "")
        rest = " ".join(rest.strip(" ,.!?").split())
        rest = re.sub(r"(?i)^(?:de |du |des |d'|de la |par )", "", rest).strip()
        if m.group(2).lower() == "playlist" and rest:
            rest = "ma playlist " + rest
        return _spotify_direct("play" if rest else "resume", sv, ctx, rest)
    if sp and not m:
        for rx, action in MEDIA:
            if action in ("volume_up", "volume_down") and rx.search(text):
                try:                                    # musique Spotify en cours : on règle SON volume
                    cur = sp.current()
                    if cur and cur.get("playing"):
                        level = sp.nudge_volume(15 if action == "volume_up" else -15)
                        args = {"action": "volume", "level": level}
                        sv.audit.record("assistant", "spotify_volume", tool="spotify", args=args, decision="auto",
                                        outcome="ok")
                        ctx.trace.append(("spotify", args, ToolResult(True, {"message": f"{level} %"})))
                        return ok(), {"name": "spotify", "args": args, "status": "ok", "approval_id": None}
                except Exception:
                    pass
                break
        for rx, action in MEDIA:
            if action in ("next", "previous", "play_pause") and rx.search(text):
                if action == "play_pause":
                    cur = sp.current()
                    action = "pause" if cur and cur.get("playing") else "resume"
                return _spotify_direct(action, sv, ctx)
    if m:
        pl = _playlist_request(m, sv, ctx)
        if pl:
            return pl
        running = _spotify_running()
        if running:                                 # déjà ouvert : on relance la lecture
            res = sv.tools.execute("media_control", {"action": "play_pause"}, ctx)
            return (ok() if res.ok else "Je n'ai pas pu relancer la musique."), _call(
                [("media_control", {"action": "play_pause"}, res)])
        res = sv.tools.execute("open_app", {"name": "spotify"}, ctx)
        if res.ok and not isinstance(res.output, dict):   # appli lancée : lecture auto une fois ouverte
            t = threading.Timer(float(sv.settings.get("assistant.music_autoplay_s", 6)), lambda: sv.tools.execute(
                "media_control", {"action": "play_pause"}, ctx))
            t.daemon = True
            t.start()
        actions.append(("open_app", {"name": "spotify"}, res))
        if res.status == "needs_approval":
            return None
        if not res.ok:
            return "Je n'ai pas trouvé Spotify sur ce PC.", _call(actions)
    else:
        m = OPEN.match(text)
        if m and not MEDIA_ONLY.search(m.group("app")):
            app = m.group("app").strip()
            res = sv.tools.execute("open_app", {"name": app}, ctx)
            if res.status == "needs_approval":
                return None                      # le modèle gère la confirmation
            return (ok() if res.ok else f"Je ne trouve pas {app} sur ce PC."), _call(
                [("open_app", {"name": app}, res)])
    for rx, action in MEDIA:
        if rx.search(text):
            res = sv.tools.execute("media_control", {"action": action}, ctx)
            actions.append(("media_control", {"action": action}, res))
            break
    if actions:
        done = [a for a in actions if a[2].ok]
        if not done:
            return "Je n'ai pas pu le faire.", _call(actions)
        web = any(a[0] == "open_app" and isinstance(a[2].output, dict) for a in done)
        return ok() + (" Version web : Spotify n'est pas installé." if web else ""), _call(actions)
    if TIME.search(text) and not WEATHER.search(text):
        return _heure(now), {"name": "fast_time", "args": {}, "status": "ok"}
    if DATE.search(text) and not WEATHER.search(text):
        return _date(now), {"name": "fast_date", "args": {}, "status": "ok"}
    if WEATHER.search(text) and not NOT_WEATHER.search(text):
        city = _city(text)
        args = {"city": city} if city else {}
        if not city and not sv.settings.get("assistant.city", ""):
            return None                      # le modèle demandera la ville
        t0 = time.monotonic()
        res = sv.tools.execute("get_weather", args, ctx)
        if not res.ok:
            log.warning("Météo rapide impossible (%s) : passage par le modèle", res.error)
            return None
        log.info("Météo instantanée en %d ms", (time.monotonic() - t0) * 1000)
        # la fenêtre météo de l'écran est envoyée pour chaque demande par core/cards.py (plus seulement « affiche »)
        return weather_reply(res.output, text), {"name": "get_weather", "args": args, "status": res.status}
    return None


def start_prefetch(sv, every_s: float = 10 * 60) -> threading.Thread | None:
    """Garde la météo de votre ville toujours fraîche en arrière-plan : la réponse est alors instantanée."""
    if not sv.settings.get("assistant.city", "") or not sv.settings.get("web.enabled", True):
        return None

    def loop():
        from ..tools.base import ToolContext
        from ..tools.weather import get_weather
        while True:
            try:
                get_weather(ToolContext(sv, actor="system"), "", 3, max_age_s=every_s - 30)
            except Exception as e:
                log.debug("Préchargement météo : %s", e)
            time.sleep(every_s)
    th = threading.Thread(target=loop, name="firmin-weather", daemon=True)
    th.start()
    return th
