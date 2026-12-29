"""Informations rapides et gratuites, sans clé ni abonnement : actualités (flux RSS) et fiches Wikipédia.

Chaque outil fait UN appel HTTP court et renvoie un texte déjà prêt à dire : pas de recherche + lecture de pages.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote

from ..security.permissions import Level
from .base import Tool, ToolContext, ToolRegistry, ToolResult, i, params, s

# Flux RSS publics et gratuits (Google Actualités en français, puis franceinfo en secours)
NEWS_FEEDS = {
    "": ["https://news.google.com/rss?hl=fr&gl=FR&ceid=FR:fr", "https://www.francetvinfo.fr/titres.rss"],
}
GNEWS_SEARCH = "https://news.google.com/rss/search?q={q}&hl=fr&gl=FR&ceid=FR:fr"
WIKI_SUMMARY = "https://fr.wikipedia.org/api/rest_v1/page/summary/{title}"
WIKI_SEARCH = "https://fr.wikipedia.org/w/api.php"


def _clean(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t or "")).strip()


def parse_rss(xml_text: str, limit: int) -> list[dict]:
    root = ET.fromstring(xml_text)
    out = []
    for item in root.iter("item"):
        title = _clean(item.findtext("title", ""))
        if not title:
            continue
        src = item.find("source")
        when = item.findtext("pubDate", "")
        try:
            when = parsedate_to_datetime(when).strftime("%d/%m %H:%M") if when else ""
        except Exception:
            pass
        out.append({"titre": title, "source": _clean(src.text) if src is not None and src.text else "",
                    "date": when, "url": item.findtext("link", "")})
        if len(out) >= limit:
            break
    return out


def get_news(ctx: ToolContext, topic: str = "", limit: int = 5) -> ToolResult:
    sv = ctx.services
    if not sv.settings.get("web.enabled", True):
        return ToolResult(False, error="Accès Internet désactivé", status="denied")
    limit = max(1, min(int(limit or 5), 10))
    urls = [GNEWS_SEARCH.format(q=quote(topic))] if topic.strip() else NEWS_FEEDS[""]
    errors = []
    for url in urls:
        try:
            r = sv.web.client.get(url, timeout=8)
            r.raise_for_status()
            items = parse_rss(r.text, limit)
            if items:
                resume = " ; ".join(re.sub(r"\s+-\s+[^-]+$", "", x["titre"]) for x in items[:3])
                return ToolResult(True, {"sujet": topic or "à la une", "titres": items, "resume": resume},
                                  sources=[{"title": x["titre"], "url": x["url"]} for x in items])
        except Exception as e:
            errors.append(f"{url.split('/')[2]} : {e}")
    return ToolResult(False, error="Actualités indisponibles : " + " ; ".join(errors or ["aucun titre"]))


def wiki_summary(ctx: ToolContext, query: str) -> ToolResult:
    sv = ctx.services
    if not sv.settings.get("web.enabled", True):
        return ToolResult(False, error="Accès Internet désactivé", status="denied")
    http = sv.web.client
    r = http.get(WIKI_SEARCH, timeout=8, params={"action": "query", "list": "search", "srsearch": query,
                                                 "format": "json", "srlimit": 1})
    r.raise_for_status()
    hits = r.json().get("query", {}).get("search", [])
    if not hits:
        return ToolResult(False, error=f"Rien trouvé sur Wikipédia pour « {query} »")
    title = hits[0]["title"]
    p = http.get(WIKI_SUMMARY.format(title=quote(title.replace(" ", "_"))), timeout=8)
    p.raise_for_status()
    d = p.json()
    url = d.get("content_urls", {}).get("desktop", {}).get("page") or \
        "https://fr.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))
    return ToolResult(True, {"titre": d.get("title", title), "resume": d.get("extract", ""),
                             "description": d.get("description", ""),
                             "image": ((d.get("thumbnail") or {}).get("source") or "")},
                      sources=[{"title": f"Wikipédia : {title}", "url": url}])


def register(reg: ToolRegistry) -> None:
    reg.register(Tool(
        "get_news", "Actualités récentes en français (titres du moment, ou sur un sujet), instantané et gratuit. "
        "Pour toute question d'actualité, plutôt que la recherche web.",
        params([], topic=s("Sujet (vide = à la une)"), limit=i("Nombre de titres (1 à 10)")),
        get_news, Level.SAFE, lambda a: f"Actualités : {a.get('topic') or 'à la une'}", "web"))
    reg.register(Tool(
        "wiki_summary", "Résumé Wikipédia (français) d'une personne, d'un lieu, d'un concept : rapide et fiable "
        "pour les questions de culture générale.",
        params(["query"], query=s("Sujet")),
        wiki_summary, Level.SAFE, lambda a: f"Wikipédia : {a.get('query')}", "web"))
