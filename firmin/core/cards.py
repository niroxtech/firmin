"""Fenêtre (carte) affichée sur l'écran de Firmin pour CHAQUE demande, adaptée à ce qui a été demandé.

`build(text, reply, trace)` choisit un gabarit d'après les outils utilisés pendant le tour (chemin rapide, outil ou
modèle) et, à défaut, fabrique une carte générique : titre court tiré de la demande + réponse résumée.
Une carte : {"kind", "title", "value", "detail", "icon", "items"?, "bar"?, "until"?}.
"""
from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
        "novembre", "décembre"]

# Pas de carte pour ces outils (ils affichent déjà la leur, ou n'apportent rien à l'écran)
SKIP = {"show_on_screen"}

FILLER = re.compile(r"(?i)^\s*(?:(?:hey|ok|dis|eh)\s+)?firmin\b[\s,.!?:-]*|"
                    r"\b(?:s'il (?:te|vous) pla[iî]t|stp|svp|merci)\b|[?!.]+\s*$")


def _clip(s: Any, n: int) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def summary(reply: str, n: int = 140) -> str:
    """Une ou deux phrases de la réponse, sans mise en forme."""
    r = re.sub(r"[*_`#>]+", "", reply or "")
    r = re.sub(r"\s+", " ", r).strip()
    parts = re.split(r"(?<=[.!?])\s+", r)
    out = ""
    for p in parts:
        if out and len(out) + len(p) + 1 > n:
            break
        out = (out + " " + p).strip()
    return _clip(out or r, n)


def title_from(text: str, n: int = 32) -> str:
    """Titre court déduit de la demande : « Firmin, c'est quoi un trou noir ? » → « C'est quoi un trou noir »."""
    t = FILLER.sub("", text or "").strip(" ,.")
    t = FILLER.sub("", t).strip(" ,.")
    return _clip(t[:1].upper() + t[1:], n) if t else "Firmin"


def _now() -> datetime:
    return datetime.now()


def _output(res) -> Any:
    return getattr(res, "output", None)


def _weather(text: str, out: dict) -> dict | None:
    from .fastpath import weather_card
    c = weather_card(out, text)
    if not c:
        return None
    try:
        d = out.get("previsions") or {}
        if "/" not in c["value"]:
            from ..tools.weather import _r
            c["detail"] = (c["detail"] + f" · {_r(d['temperature_2m_min'][0])}° / {_r(d['temperature_2m_max'][0])}°"
                           ).strip(" ·")
    except (KeyError, IndexError, TypeError, ImportError):
        pass
    try:
        c.update(_weather_more(out, int(c.pop("day", 0) or 0), c.pop("part", "")))
    except Exception:
        pass
    return {"kind": "weather", **c}


def _hhmm(iso: str) -> str:
    return str(iso or "")[11:16].replace(":", "h")


def _weather_more(out: dict, day: int = 0, part: str = "") -> dict:
    """Tout ce que la météo sait : ressenti, vent, humidité, pluie, UV, soleil, heure par heure et 5 jours.
    Pour un autre jour (« demain soir ») : ce jour-là, heure par heure."""
    from ..tools.weather import WMO, _r
    cur, d, h = out.get("actuel") or {}, out.get("previsions") or {}, out.get("heures") or {}
    if day or part:
        return _weather_day_more(out, day, part)
    items = []
    line = []
    if "apparent_temperature" in cur:
        line.append(f"ressenti {_r(cur['apparent_temperature'])}°")
    if "wind_speed_10m" in cur:
        line.append(f"vent {_r(cur['wind_speed_10m'])} km/h")
    if cur.get("relative_humidity_2m") is not None:
        line.append(f"humidité {_r(cur['relative_humidity_2m'])} %")
    if line:
        items.append("Maintenant : " + ", ".join(line))
    pp = (d.get("precipitation_probability_max") or [None])[0]
    uv = cur.get("uv_index", (d.get("uv_index_max") or [None])[0])
    extra = ([f"pluie {pp} %"] if pp is not None else []) + ([f"UV {round(float(uv), 1)}"] if uv is not None else [])
    if d.get("sunrise"):
        extra.append(f"soleil {_hhmm(d['sunrise'][0])} → {_hhmm(d['sunset'][0])}")
    if extra:
        items.append("Journée : " + ", ".join(extra))
    days = ["Aujourd'hui", "Demain"] + [JOURS[(datetime.now().weekday() + k) % 7].capitalize() for k in range(2, 5)]
    for k in range(min(5, len(d.get("time") or []))):
        p = (d.get("precipitation_probability_max") or [None] * 5)[k]
        items.append(f"{days[k]} : {WMO.get(d['weather_code'][k], '')}, {_r(d['temperature_2m_min'][k])}° / "
                     f"{_r(d['temperature_2m_max'][k])}°" + (f", pluie {p} %" if p is not None else ""))
    more = {"items": items, "wide": True, "seconds": 20}
    times, temps = h.get("time") or [], h.get("temperature_2m") or []
    if times and temps:
        now = datetime.now().strftime("%Y-%m-%dT%H")
        i = next((k for k, t in enumerate(times) if t[:13] >= now), 0)
        vals = [float(x) for x in temps[i:i + 25] if x is not None]
        probs = h.get("precipitation_probability") or []
        # heure par heure sur 24 h (toutes les 2 h), en 2 lignes
        hrs = []
        for k in range(i, min(i + 24, len(times)), 2):
            p = probs[k] if k < len(probs) and probs[k] is not None else None
            hrs.append(f"{_hhmm(times[k])[:2]}h {_r(temps[k])}°" + (f" {p}%" if p else ""))
        if hrs:
            items.insert(2, "Prochaines heures : " + " · ".join(hrs[:6]))
            if len(hrs) > 6:
                items.insert(3, "Puis : " + " · ".join(hrs[6:12]))
        if len(vals) > 2:
            lo = min(vals) - 1
            rain = [float(x or 0) for x in probs[i:i + 25]]
            more["chart"] = {"series": [{"values": [v - lo for v in vals], "max": max(vals) - lo + 1}]
                             + ([{"values": rain, "max": 100}] if rain else []),
                             "labels": ["maintenant", ("demain " if times[min(i + 24, len(times) - 1)][:10] != times[i][:10]
                                                       else "") + _hhmm(times[min(i + 24, len(times) - 1)])],
                             "legend": [f"température {_r(min(vals))}° → {_r(max(vals))}°", "risque de pluie"]}
    return more


def _weather_day_more(out: dict, day: int, part: str) -> dict:
    from ..tools.weather import _r
    from .fastpath import _day_hours, day_summary
    s = day_summary(out, day, part) or {}
    d, h = out.get("previsions") or {}, out.get("heures") or {}
    items = []
    if s:
        items.append(f"Ressenti {s['feel_min']}° à {s['feel_max']}° · vent jusqu'à {s['wind']} km/h"
                     + (f" · pluie {s['rain']} %" if s.get("rain") is not None else ""))
    try:
        items.append(f"Soleil {_hhmm(d['sunrise'][day])} → {_hhmm(d['sunset'][day])}"
                     + (f" · UV {round(float(d['uv_index_max'][day]), 1)}" if d.get("uv_index_max") else "")
                     + (f" · {d['precipitation_sum'][day]} mm" if d.get("precipitation_sum") else ""))
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    idx = _day_hours(out, day, part)
    times, temps, probs = h.get("time") or [], h.get("temperature_2m") or [], h.get("precipitation_probability") or []
    step = 1 if len(idx) <= 8 else 2
    hrs = [f"{times[i][11:13]}h {_r(temps[i])}°" + (f" {probs[i]}%" if i < len(probs) and probs[i] else "")
           for i in idx[::step] if temps[i] is not None]
    for n in range(0, len(hrs), 6):
        items.append(("Heure par heure : " if n == 0 else "") + " · ".join(hrs[n:n + 6]))
    more = {"items": items, "wide": True, "seconds": 20}
    vals = [float(temps[i]) for i in idx if temps[i] is not None]
    if len(vals) > 2:
        lo = min(vals) - 1
        more["chart"] = {"series": [{"values": [v - lo for v in vals], "max": max(vals) - lo + 1},
                                    {"values": [float(probs[i] or 0) for i in idx if i < len(probs)], "max": 100}],
                         "labels": [_hhmm(times[idx[0]]), _hhmm(times[idx[-1]])],
                         "legend": [f"température {_r(min(vals))}° → {_r(max(vals))}°", "risque de pluie"]}
    return more


def _sentences(text: str, n: int = 6, width: int = 110) -> list[str]:
    """La réponse complète, phrase par phrase (pour remplir la fenêtre au lieu d'une seule phrase)."""
    r = re.sub(r"[*_`#>]+", "", text or "")
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", r) if p.strip()]
    return [_clip(p, width) for p in parts[:n]]


def _time_items(n: datetime) -> list[str]:
    week = n.isocalendar()[1]
    left = (datetime(n.year, 12, 31) - n).days
    return [f"{JOURS[n.weekday()].capitalize()} {n.day} {MOIS[n.month - 1]} {n.year}",
            f"Semaine {week} · jour {n.timetuple().tm_yday} de l'année · encore {left} jours"]


def _kv_items(out: Any, n: int = 8) -> list[str]:
    """Une sortie d'outil lisible : listes et dictionnaires simples en lignes « clé : valeur »."""
    items: list[str] = []
    if isinstance(out, list):
        for x in out[:n]:
            if isinstance(x, dict):
                name = x.get("titre") or x.get("title") or x.get("nom") or x.get("name") or ""
                rest = [f"{v}" for k, v in x.items() if k in ("statut", "status", "date", "montant", "quand", "client",
                                                             "priorite", "priority", "due") and v]
                items.append(_clip(" · ".join([str(name)] + rest), 90))
            else:
                items.append(_clip(x, 90))
    elif isinstance(out, dict):
        for k, v in out.items():
            if k in ("message", "card", "resume") or v in (None, "", [], {}):
                continue
            if isinstance(v, list):
                items.extend(_kv_items(v, n - len(items)))
            elif not isinstance(v, dict):
                items.append(_clip(f"{k.replace('_', ' ').capitalize()} : {v}", 90))
            if len(items) >= n:
                break
    return [i for i in items if i][:n]


def _from_tool(name: str, args: dict, res, text: str, reply: str) -> dict | None:
    out = _output(res)
    status = getattr(res, "status", "ok")
    if status == "needs_approval":
        return {"kind": "confirm", "title": "Confirmation", "value": "Oui ou non ?",
                "detail": summary(reply, 120) or _clip(getattr(res, "error", ""), 120), "icon": "question"}
    if not getattr(res, "ok", False):
        return None
    if name == "get_weather" and isinstance(out, dict):
        return _weather(text, out)
    if name == "current_time":
        n = _now()
        return {"kind": "time", "title": "Heure", "value": n.strftime("%H:%M"),
                "detail": f"{JOURS[n.weekday()]} {n.day} {MOIS[n.month - 1]}", "icon": "clock", "items": _time_items(n)}
    if name == "set_timer" and isinstance(out, dict):
        secs = int(out.get("dans_secondes") or 0)
        end = datetime.fromtimestamp(time.time() + secs)
        return {"kind": "timer", "title": out.get("pour") or "Minuteur", "value": f"{secs // 60:02d}:{secs % 60:02d}",
                "detail": "Je vous préviens à la fin", "icon": "timer", "until": time.time() + secs, "total": secs,
                "items": [f"Fin à {end.strftime('%Hh%M')}" + (f" · {secs // 60} min {secs % 60:02d} s" if secs >= 60
                                                             else f" · {secs} s")], "seconds": min(max(secs, 8), 30)}
    if name == "media_control":
        action = str(args.get("action", ""))
        if "volume" in action or action == "mute":
            label = {"volume_up": "Volume monté", "volume_down": "Volume baissé", "mute": "Son coupé / rétabli"}
            return {"kind": "volume", "title": "Volume", "value": label.get(action, "Volume"), "detail": "",
                    "icon": "volume", "bar": 0.0 if action == "mute" else (0.7 if action == "volume_up" else 0.35)}
        label = {"play_pause": "Lecture / pause", "next": "Morceau suivant", "previous": "Morceau précédent",
                 "stop": "Arrêt"}
        return {"kind": "music", "title": "Musique", "value": label.get(action, "Musique"), "detail": "",
                "icon": "music"}
    if name == "spotify":
        action = str(args.get("action", ""))
        o = out if isinstance(out, dict) else {}
        if action == "volume":
            lvl = max(0, min(100, int(args.get("level") or 0)))
            return {"kind": "volume", "title": "Volume Spotify", "value": f"{lvl} %", "detail": "", "icon": "volume",
                    "bar": lvl / 100}
        value = o.get("title") or o.get("lance") or {"pause": "Pause", "resume": "Lecture", "next": "Suivant",
                                                     "previous": "Précédent"}.get(action, "Musique")
        items = [x for x in [f"Album : {o['album']}" if o.get("album") else "",
                             f"Sur : {o['device']}" if o.get("device") else "",
                             f"Action : {action}" if action else ""] if x]
        items += [_clip(x, 70) for x in (o.get("items") or [])[:8]]
        return {"kind": "music", "title": "Spotify", "value": _clip(value, 30), "detail": o.get("artist", "")
                or summary(o.get("message", ""), 100), "items": items,
                "icon": "music", **({"cover": o["cover"]} if o.get("cover") else {})}
    if name == "open_app":
        app =str(args.get("name", "")).strip()
        music = app.lower() in ("spotify", "deezer", "musique")
        return {"kind": "music" if music else "app", "title": "Musique" if music else "Application",
                "value": _clip(app.capitalize(), 22), "detail": "Ouvert" if not isinstance(out, dict) else
                "Version web", "icon": "music" if music else "app"}
    if name in ("open_path", "list_dir", "create_folder", "organize_folder"):
        p = str(args.get("path", "")).rstrip("\\/")
        return {"kind": "folder", "title": "Dossier", "value": _clip(re.split(r"[\\/]", p)[-1] or p, 22),
                "detail": _clip(p, 90), "icon": "folder"}
    if name in ("open_url", "open_settings", "open_chat"):
        return {"kind": "app", "title": "Ouvert", "value": _clip(args.get("url") or args.get("page")
                                                                 or args.get("app") or "", 24),
                "detail": summary(reply, 90), "icon": "app"}
    if name == "get_news" and isinstance(out, dict):
        items = [_clip(re.sub(r"\s+-\s+[^-]+$", "", x.get("titre", "")), 80)
                 + (f" — {x['source']}" if x.get("source") else "") for x in (out.get("titres") or [])[:7]]
        return {"kind": "news", "title": "Actualités · " + str(out.get("sujet") or "à la une"), "value": "",
                "detail": f"{len(out.get('titres') or [])} titres", "items": items, "icon": "news", "wide": True,
                "seconds": 20}
    if name == "web_search":
        items = []
        if isinstance(out, list):
            items = [_clip(x.get("title", ""), 70) for x in out[:3] if isinstance(x, dict)]
        elif isinstance(out, dict):
            items = [_clip(x.get("title", ""), 70) for x in (out.get("results") or [])[:3] if isinstance(x, dict)]
        src = [s for s in getattr(res, "sources", []) if isinstance(s, dict)]
        items = items or [_clip(s.get("title", ""), 70) for s in src[:5]]
        doms = sorted({re.sub(r"^www\.", "", re.sub(r"^https?://([^/]+).*", r"\1", s.get("url", ""))) for s in src
                       if s.get("url")})[:4]
        return {"kind": "search", "title": "Recherche · " + _clip(args.get("query", ""), 30), "value": "",
                "detail": summary(reply, 160), "items": items + _sentences(reply, 3)
                + ([f"Sources : {', '.join(doms)}"] if doms else []), "icon": "search", "wide": True, "seconds": 20}
    if name in ("browse_page", "fetch_page"):
        return {"kind": "search", "title": "Page web · " + _clip(re.sub(r"^https?://", "", args.get("url", "")), 30),
                "value": "", "detail": summary(reply, 160), "items": _sentences(reply, 6)[1:], "icon": "search",
                "wide": True}
    if name == "wiki_summary" and isinstance(out, dict):
        return {"kind": "wiki", "title": "Wikipédia · " + _clip(out.get("titre", ""), 30),
                "value": "", "detail": _clip(out.get("description", ""), 90),
                "items": _sentences(out.get("resume", ""), 6, 130), "icon": "book", "wide": True, "seconds": 20,
                **({"cover": out["image"]} if out.get("image") else {})}
    if name in ("remember", "update_memory", "record_decision"):
        return {"kind": "memory", "title": "Retenu", "value": "",
                "detail": _clip(args.get("content") or args.get("decision") or summary(reply), 140), "icon": "memory"}
    if name in ("recall", "forget"):
        return {"kind": "memory", "title": "Mémoire", "value": "", "detail": summary(reply, 140), "icon": "memory"}
    if name in ("add_task", "update_task", "list_tasks", "add_goal", "update_goal"):
        items = []
        if name == "list_tasks" and isinstance(out, list):
            items = [_clip(x.get("title", ""), 60) + (f" · {x['status']}" if x.get("status") else "")
                     + (f" · {x['due']}" if x.get("due") else "") for x in out[:10] if isinstance(x, dict)]
        return {"kind": "tasks", "title": "Tâches", "value": "" if items else _clip(args.get("title", ""), 26),
                "detail": "" if items else summary(reply, 110), "items": items, "icon": "task"}
    if name in ("work_on_project", "claude_jobs", "project_overview", "create_project", "list_projects"):
        return {"kind": "code", "title": "Projet · " + _clip(args.get("project", "") or "Firmin", 22),
                "value": "", "detail": summary(reply, 140), "icon": "code"}
    if name in ("system_info", "processes", "list_apps", "list_windows", "screenshot", "kill_app", "window_action",
                "power", "clipboard"):
        items = []
        if name == "system_info" and isinstance(out, dict):
            gp = out.get("gpus") or []
            items = [x for x in [
                f"Processeur : {out.get('cpu', '')} · {out.get('cpu_cores_physical', '?')} cœurs"
                + (f" · {out['cpu_percent']} % utilisé" if out.get("cpu_percent") is not None else ""),
                f"Mémoire : {out.get('ram_free_gb', '?')} Go libres sur {out.get('ram_gb', '?')} Go" if out.get("ram_gb")
                else "",
                *[f"Carte graphique : {g.get('name', g) if isinstance(g, dict) else g}" for g in gp[:2]],
                (f"Batterie : {out['battery']['percent']:.0f} %" + (" (branché)" if out['battery'].get('plugged') else ""))
                if isinstance(out.get("battery"), dict) else ""] if x]
        else:
            items = _kv_items(out, 8) or _sentences(reply, 5)[1:]
        return {"kind": "app", "title": "PC · " + name.replace("_", " "), "value": "", "detail": summary(reply, 140),
                "items": items, "icon": "app"}
    return None


def enrich(card: dict | None, sv) -> dict | None:
    """Ce que seule la session sait : heure/date → minuteurs en cours."""
    if not card or card.get("kind") not in ("time", "date"):
        return card
    items = list(card.get("items") or [])
    try:
        from ..tools.pc_tools import _timers
        for _t, end, label in sorted(_timers.values(), key=lambda x: x[1])[:3]:
            left = max(0, int(end - time.time()))
            items.append(f"Minuteur {label or ''} : encore {left // 60} min {left % 60:02d} s".replace("  ", " "))
    except Exception:
        pass
    return {**card, "items": items}


def build(text: str, reply: str, trace: list | None, calls: list | None = None) -> dict | None:
    """Carte du tour. `trace` : [(nom, args, ToolResult)] des outils exécutés ; `calls` : appels du tour (pour les
    réponses instantanées sans outil : heure, date)."""
    trace = list(trace or [])
    if any(n in SKIP for n, _a, _r in trace):
        return None
    names = [c.get("name") for c in (calls or []) if isinstance(c, dict)]
    if "fast_time" in names:
        n = _now()
        return {"kind": "time", "title": "Heure", "value": n.strftime("%H:%M"),
                "detail": f"{JOURS[n.weekday()]} {n.day} {MOIS[n.month - 1]}", "icon": "clock", "items": _time_items(n)}
    if "fast_date" in names:
        n = _now()
        return {"kind": "date", "title": "Aujourd'hui", "value": f"{n.day} {MOIS[n.month - 1]}",
                "detail": f"{JOURS[n.weekday()].capitalize()} {n.year}", "icon": "calendar", "items": _time_items(n)}
    # l'outil le plus parlant : une demande de confirmation d'abord, sinon le dernier outil qui a donné une carte
    for name, args, res in trace:
        if getattr(res, "status", "") == "needs_approval":
            return _from_tool(name, args or {}, res, text, reply)
    for name, args, res in reversed(trace):
        try:
            card = _from_tool(name, args or {}, res, text, reply)
        except Exception:
            card = None
        if card:
            return card
    if not (reply or "").strip():
        return None
    used = [n for n, _a, _r in trace]
    rest = _sentences(reply, 8, 130)[1:]
    return {"kind": "generic", "title": title_from(text), "value": "", "detail": summary(reply), "icon": "info",
            "items": rest + [f"Question : {_clip(text, 90)}"] + ([f"Outils : {', '.join(used[:4])}"] if used else []),
            "wide": len(rest) > 2, "seconds": min(30, 8 + 2 * len(rest))}
