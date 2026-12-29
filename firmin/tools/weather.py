"""Météo instantanée et gratuite via Open-Meteo (sans clé, sans compte ; données CC-BY 4.0).

Un seul appel rapide (~0,3 s) au lieu d'une recherche web + lecture de pages : la réponse vocale arrive vite.
La ville par défaut est `assistant.city` (réglable dans Paramètres, ou mémorisée quand l'utilisateur la donne).
"""
from __future__ import annotations

import re
import threading
import time

from ..security.permissions import Level
from .base import Tool, ToolContext, ToolRegistry, ToolResult, i, params, s

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# Codes météo WMO → français
WMO = {0: "ciel dégagé", 1: "plutôt dégagé", 2: "partiellement nuageux", 3: "couvert", 45: "brouillard",
       48: "brouillard givrant", 51: "bruine légère", 53: "bruine", 55: "bruine forte", 56: "bruine verglaçante",
       57: "bruine verglaçante forte", 61: "pluie faible", 63: "pluie", 65: "forte pluie", 66: "pluie verglaçante",
       67: "forte pluie verglaçante", 71: "neige faible", 73: "neige", 75: "forte neige", 77: "grains de neige",
       80: "averses faibles", 81: "averses", 82: "fortes averses", 85: "averses de neige",
       86: "fortes averses de neige", 95: "orages", 96: "orages avec grêle", 99: "violents orages avec grêle"}
JOURS = ["aujourd'hui", "demain", "après-demain"]


def _r(x) -> int:
    return int(round(float(x)))


CACHE_TTL_S = 15 * 60
_cache: dict[tuple[str, int], tuple[float, "ToolResult"]] = {}
_geo: dict[str, dict] = {}
_lock = threading.Lock()


def clear_cache() -> None:
    with _lock:
        _cache.clear()
        _geo.clear()


def get_weather(ctx: ToolContext, city: str = "", days: int = 2, max_age_s: float = CACHE_TTL_S) -> ToolResult:
    """Avec cache (15 min) : la 2e question de la journée répond instantanément, sans Internet."""
    sv = ctx.services
    key_city = (city or sv.settings.get("assistant.city", "") or "").strip().lower()
    days = max(1, min(int(days or 2), 3))
    with _lock:
        hit = _cache.get((key_city, days)) or _cache.get((key_city, 3))
    if hit and time.time() - hit[0] < max_age_s:
        res = hit[1]
    else:
        res = _fetch_weather(ctx, city, 3)          # on garde toujours 3 jours en cache
        if not res.ok:
            return res
        with _lock:
            _cache[(key_city, 3)] = (time.time(), res)
    out = dict(res.output)
    out["resume"] = " ".join(out["phrases"][:1 + days])
    return ToolResult(True, out, sources=res.sources)


def _fetch_weather(ctx: ToolContext, city: str = "", days: int = 3) -> ToolResult:
    sv = ctx.services
    if not sv.settings.get("web.enabled", True):
        return ToolResult(False, error="Accès Internet désactivé", status="denied")
    city = (city or sv.settings.get("assistant.city", "") or "").strip()
    if not city:
        return ToolResult(False, error="Ville inconnue : demande à l'utilisateur sa ville (puis retiens-la avec "
                                       "remember, et propose de la régler dans Paramètres → assistant.city).")
    http = sv.web.client
    # « Saint-Denis 93200 » : plusieurs communes portent le même nom, le code postal choisit la bonne
    m = re.search(r"\b(\d{5})\b", city)
    postcode = m.group(1) if m else ""
    name_only = re.sub(r"[\s,]*\b\d{5}\b[\s,]*", " ", city).strip(" ,") or city
    place = _geo.get(city.lower())
    if place is None:
        g = http.get(GEO_URL, params={"name": name_only, "count": 10 if postcode else 1, "language": "fr",
                                      "format": "json"}, timeout=4)
        g.raise_for_status()
        found = (g.json().get("results") or [])
        if postcode:
            exact = [r for r in found if postcode in (r.get("postcodes") or [])]
            dept = [r for r in found if r.get("country_code") == "FR" and
                    any(str(pc)[:2] == postcode[:2] for pc in (r.get("postcodes") or []))]
            found = exact or dept or found
        if not found:
            return ToolResult(False, error=f"Ville introuvable : {city}")
        place = found[0]
        _geo[city.lower()] = place
    days = max(1, min(int(days or 2), 3))
    # 7 jours (« lundi » marche toute la semaine), l'heure par heure et le détail (humidité, UV, soleil) pour la fenêtre ; la phrase dite reste courte
    f = http.get(FORECAST_URL, timeout=4, params={
        "latitude": place["latitude"], "longitude": place["longitude"], "timezone": "auto", "forecast_days": 7,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,precipitation,"
                   "relative_humidity_2m,uv_index",
        "hourly": "temperature_2m,precipitation_probability,weather_code,apparent_temperature,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset,"
                 "uv_index_max,apparent_temperature_max,apparent_temperature_min,wind_speed_10m_max,precipitation_sum"})
    f.raise_for_status()
    data = f.json()
    cur, daily = data.get("current", {}), data.get("daily", {})
    name = place.get("name", city)
    # phrases simples, sans parenthèses ni deux-points : elles sont lues à voix haute
    t, feel = _r(cur.get('temperature_2m', 0)), _r(cur.get('apparent_temperature', 0))
    parts = [f"À {name}, il fait {t} degrés" + (f", ressenti {feel}" if feel != t else "")
             + f", {WMO.get(cur.get('weather_code'), 'temps indéterminé')}, "
             f"vent à {_r(cur.get('wind_speed_10m', 0))} km/h."]
    for k in range(min(days, len(daily.get("time", [])))):
        pp = (daily.get("precipitation_probability_max") or [None] * 3)[k]
        parts.append(f"{JOURS[k].capitalize()}, {WMO.get(daily['weather_code'][k], 'temps variable')}, "
                     f"entre {_r(daily['temperature_2m_min'][k])} et {_r(daily['temperature_2m_max'][k])} degrés"
                     + (f", {pp} % de risque de pluie." if pp is not None else "."))
    out = {"ville": name, "pays": place.get("country", ""), "resume": " ".join(parts), "phrases": parts,
           "actuel": cur, "previsions": daily, "heures": data.get("hourly", {})}
    return ToolResult(True, out, sources=[{"title": "Open-Meteo", "url": "https://open-meteo.com/"}])


def register(reg: ToolRegistry) -> None:
    reg.register(Tool(
        "get_weather",
        "Météo actuelle et prévisions (jusqu'à 3 jours) d'une ville, instantanée et gratuite. À utiliser pour "
        "TOUTE question de météo, plutôt que la recherche web. Sans ville : ville habituelle de l'utilisateur. "
        "Reprends le champ « resume » tel quel ou en plus court.",
        params([], city=s("Ville (vide = ville habituelle)"), days=i("Nombre de jours (1 à 3)")),
        get_weather, Level.SAFE, lambda a: f"Météo : {a.get('city') or 'ville habituelle'}", "web"))
