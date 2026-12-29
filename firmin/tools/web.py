"""Recherche web gratuite sans clé API : DuckDuckGo (HTML), SearXNG auto-hébergé (optionnel), Wikipédia."""
from __future__ import annotations

import html
import ipaddress
import logging
import re
import socket
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from ..security.permissions import Level
from .base import Tool, ToolContext, ToolRegistry, ToolResult, i, params, s

log = logging.getLogger(__name__)


class _DDGParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict] = []
        self._cur: dict | None = None
        self._field: str | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "") or ""
        if tag == "a" and "result__a" in cls:
            self._cur = {"title": "", "url": _ddg_url(a.get("href", "")), "snippet": ""}
            self.results.append(self._cur)
            self._field = "title"
        elif tag in ("a", "div", "td") and "result__snippet" in cls and self._cur is not None:
            self._field = "snippet"

    def handle_endtag(self, tag):
        if tag in ("a", "div", "td"):
            self._field = None

    def handle_data(self, data):
        if self._cur is not None and self._field:
            self._cur[self._field] += data


def _ddg_url(href: str) -> str:
    if "uddg=" in href:
        q = parse_qs(urlparse(href).query)
        return unquote(q.get("uddg", [href])[0])
    if href.startswith("//"):
        return "https:" + href
    return href


def parse_ddg(page: str) -> list[dict]:
    p = _DDGParser()
    p.feed(page)
    out = []
    for r in p.results:
        url = r["url"]
        if not url.startswith("http") or "duckduckgo.com/y.js" in url:
            continue  # publicités
        out.append({"title": " ".join(r["title"].split()), "url": url, "snippet": " ".join(r["snippet"].split())})
    return out


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg", "iframe"}
    BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "br", "section", "article", "blockquote"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3"):
            self.parts.append("## ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        t = html.unescape("".join(self.parts))
        t = re.sub(r"[ \t\r\f\v]+", " ", t)
        lines = [ln.strip() for ln in t.split("\n")]
        return "\n".join(ln for ln in lines if len(ln) > 1)


def extract_text(page: str) -> tuple[str, str]:
    p = _TextExtractor()
    p.feed(page)
    return p.title.strip(), p.text()


def _is_public_host(url: str) -> bool:
    """Empêche Firmin d'interroger le réseau local (protection SSRF)."""
    host = urlparse(url).hostname or ""
    if host in {"localhost"} or host.endswith(".local"):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return True  # résolution impossible : la requête échouera d'elle-même
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return False
    return True


MAX_REDIRECTS = 8


class WebClient:
    def __init__(self, settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.client = httpx.Client(
            headers={"User-Agent": settings.get("web.user_agent"), "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.6"},
            timeout=settings.get("web.timeout_s", 20), follow_redirects=True, transport=transport)

    def search(self, query: str, max_results: int | None = None) -> list[dict]:
        n = max_results or self.settings.get("web.max_results", 6)
        errors = []
        searx = self.settings.get("web.searxng_url")
        if searx:
            try:
                r = self.client.get(searx.rstrip("/") + "/search", params={"q": query, "format": "json",
                                                                            "language": "fr"})
                r.raise_for_status()
                res = [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")}
                       for x in r.json().get("results", [])]
                if res:
                    return res[:n]
            except Exception as e:
                errors.append(f"searxng: {e}")
        try:
            r = self.client.post("https://html.duckduckgo.com/html/", data={"q": query, "kl": "fr-fr"})
            r.raise_for_status()
            res = parse_ddg(r.text)
            if res:
                return res[:n]
            errors.append("duckduckgo: aucun résultat (ou limitation temporaire)")
        except Exception as e:
            errors.append(f"duckduckgo: {e}")
        try:
            r = self.client.get("https://fr.wikipedia.org/w/api.php",
                                params={"action": "query", "list": "search", "srsearch": query, "format": "json",
                                        "srlimit": n})
            r.raise_for_status()
            return [{"title": x["title"], "url": "https://fr.wikipedia.org/wiki/" + x["title"].replace(" ", "_"),
                     "snippet": re.sub(r"<[^>]+>", "", x.get("snippet", ""))}
                    for x in r.json().get("query", {}).get("search", [])]
        except Exception as e:
            errors.append(f"wikipedia: {e}")
        raise RuntimeError("Recherche indisponible : " + " ; ".join(errors))

    def fetch(self, url: str, max_chars: int | None = None) -> dict:
        if not re.match(r"^https?://", url):
            raise ValueError("URL http(s) requise")
        # chaque redirection est revérifiée : une page publique ne doit pas pouvoir mener au réseau local
        for _ in range(MAX_REDIRECTS + 1):
            if not _is_public_host(url):
                raise PermissionError("Adresse locale ou privée refusée")
            r = self.client.get(url, follow_redirects=False)
            if not r.has_redirect_location:
                break
            url = str(r.url.join(r.headers["location"]))
            if not re.match(r"^https?://", url):
                raise PermissionError("Redirection refusée")
        else:
            raise RuntimeError("Trop de redirections")
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        limit = max_chars or self.settings.get("web.fetch_max_chars", 12000)
        if "html" in ctype:
            title, text = extract_text(r.text)
        elif "text" in ctype or "json" in ctype:
            title, text = url, r.text
        else:
            raise RuntimeError(f"Type de contenu non pris en charge : {ctype}")
        return {"url": str(r.url), "title": title, "content": text[:limit], "truncated": len(text) > limit}


def web_search(ctx: ToolContext, query: str, max_results: int = 6) -> ToolResult:
    if not ctx.services.settings.get("web.enabled", True):
        return ToolResult(False, error="Recherche web désactivée", status="denied")
    res = ctx.services.web.search(query, max_results)
    return ToolResult(True, res, sources=[{"title": r["title"], "url": r["url"]} for r in res])


def fetch_page(ctx: ToolContext, url: str, max_chars: int = 12000) -> ToolResult:
    if not ctx.services.settings.get("web.enabled", True):
        return ToolResult(False, error="Accès web désactivé", status="denied")
    page = ctx.services.web.fetch(url, max_chars)
    if len(page.get("content", "")) < 300:            # page faite en JavaScript : on l'ouvre dans un vrai navigateur
        try:
            from .browser import render_page
            rendered = render_page(ctx.services, url, max_chars)
            if len(rendered.get("content", "")) > len(page.get("content", "")):
                page = rendered
        except Exception as e:
            log.info("Navigateur piloté indisponible pour %s : %s", url, e)
    return ToolResult(True, page, sources=[{"title": page["title"], "url": page["url"]}])


def register(reg: ToolRegistry) -> None:
    reg.register(Tool("web_search", "Recherche sur Internet (gratuit, sans clé). Renvoie titres, URL et extraits.",
                      params(["query"], query=s("Requête"), max_results=i("Nombre de résultats")),
                      web_search, Level.SAFE, lambda a: f"Recherche web : {a.get('query')}", "web"))
    reg.register(Tool("fetch_page", "Télécharge une page web publique et en extrait le texte pour l'analyser.",
                      params(["url"], url=s("URL"), max_chars=i("Limite de caractères")),
                      fetch_page, Level.SAFE, lambda a: f"Lire {a.get('url')}", "web"))
