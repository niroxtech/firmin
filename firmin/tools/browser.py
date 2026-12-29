"""Navigateur piloté (Playwright, local et gratuit) + options payantes/à quota branchées seulement avec une clé.

- browse_page : ouvre une vraie page (JavaScript compris : Instagram, sites modernes…) dans Edge ou Chrome DÉJÀ
  installés (aucun navigateur téléchargé), en arrière-plan, et en lit le texte. Peut aussi la photographier.
- Firecrawl (palier gratuit : 1 000 crédits/mois, 0 €) : utilisé à la place de Playwright s'il manque,
  seulement si une clé est configurée ([web] firecrawl_key ou variable FIRECRAWL_API_KEY).
- Perplexity (PAYANT, pas de palier gratuit) : outil ask_perplexity enregistré UNIQUEMENT si une clé est configurée.
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

from .base import Level, Tool, ToolContext, ToolRegistry, ToolResult, b, i, params, s
from .web import _is_public_host, extract_text

log = logging.getLogger(__name__)


def playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except Exception:
        return False


def _key(settings, name: str, env: str) -> str:
    return (settings.get(f"web.{name}", "") or os.environ.get(env, "")).strip()


def _render(url: str, wait_s: float, screenshot: Path | None, settings) -> dict:
    from playwright.sync_api import sync_playwright
    channels = [c for c in [settings.get("web.browser_channel", ""), "msedge", "chrome"] if c]
    with sync_playwright() as p:
        browser, err = None, None
        for ch in channels:
            try:
                browser = p.chromium.launch(channel=ch, headless=True)
                break
            except Exception as e:
                err = e
        if browser is None:
            try:
                browser = p.chromium.launch(headless=True)      # Chromium de Playwright, s'il a été installé
            except Exception:
                raise RuntimeError(f"Aucun navigateur utilisable (Edge/Chrome) : {err}")
        try:
            page = browser.new_page(locale="fr-FR", viewport={"width": 1366, "height": 900})
            page.goto(url, wait_until="domcontentloaded", timeout=int(settings.get("web.timeout_s", 20) * 1000))
            try:
                page.wait_for_load_state("networkidle", timeout=int(wait_s * 1000))
            except Exception:
                pass
            if not _is_public_host(page.url):           # redirigé vers le réseau local
                raise PermissionError("Adresse locale ou privée refusée")
            title, text = extract_text(page.content())
            if screenshot is not None:
                page.screenshot(path=str(screenshot), full_page=False)
            return {"url": page.url, "title": title or page.title(), "content": text}
        finally:
            browser.close()


def _firecrawl(url: str, key: str, client) -> dict:
    r = client.post("https://api.firecrawl.dev/v2/scrape", headers={"Authorization": f"Bearer {key}"},
                    json={"url": url, "formats": ["markdown"], "onlyMainContent": True}, timeout=60)
    r.raise_for_status()
    data = r.json().get("data", {}) or {}
    meta = data.get("metadata", {}) or {}
    return {"url": meta.get("sourceURL", url), "title": meta.get("title", url), "content": data.get("markdown", "")}


def render_page(services, url: str, max_chars: int = 12000, wait_s: float = 4.0,
                screenshot: Path | None = None) -> dict:
    """Page rendue (JavaScript exécuté) : Playwright local, sinon Firecrawl si une clé existe."""
    if not re.match(r"^https?://", url):
        raise ValueError("URL http(s) requise")
    if not _is_public_host(url):
        raise PermissionError("Adresse locale ou privée refusée")
    st = services.settings
    if playwright_available():
        page = _render(url, wait_s, screenshot, st)
        page["via"] = "playwright"
    else:
        key = _key(st, "firecrawl_key", "FIRECRAWL_API_KEY")
        if not key:
            raise RuntimeError("Navigateur piloté non installé : lancez `pip install playwright` dans le venv "
                               "(utilise Edge/Chrome déjà présents, gratuit).")
        page = _firecrawl(url, key, services.web.client)
        page["via"] = "firecrawl"
    text = page.get("content", "")
    page["truncated"] = len(text) > max_chars
    page["content"] = text[:max_chars]
    return page


def browse_page(ctx: ToolContext, url: str, screenshot: bool = False, max_chars: int = 12000) -> ToolResult:
    if not ctx.services.settings.get("web.enabled", True):
        return ToolResult(False, error="Accès web désactivé", status="denied")
    shot = None
    if screenshot:
        d = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Pictures" / "Firmin"
        d.mkdir(parents=True, exist_ok=True)
        shot = d / f"page-{time.strftime('%Y%m%d-%H%M%S')}.png"
    page = render_page(ctx.services, url, max_chars, screenshot=shot)
    if shot is not None:
        page["screenshot"] = str(shot)
    return ToolResult(True, page, sources=[{"title": page.get("title", url), "url": page.get("url", url)}])


def ask_perplexity(ctx: ToolContext, question: str) -> ToolResult:
    key = _key(ctx.services.settings, "perplexity_key", "PERPLEXITY_API_KEY")
    if not key:
        return ToolResult(False, error="Pas de clé Perplexity configurée", status="denied")
    r = ctx.services.web.client.post(
        "https://api.perplexity.ai/chat/completions", headers={"Authorization": f"Bearer {key}"},
        json={"model": ctx.services.settings.get("web.perplexity_model", "sonar"),
              "messages": [{"role": "user", "content": question}]}, timeout=60)
    r.raise_for_status()
    data = r.json()
    answer = data["choices"][0]["message"]["content"]
    cites = data.get("citations") or [x.get("url") for x in data.get("search_results", []) if x.get("url")]
    return ToolResult(True, {"answer": answer, "citations": cites},
                      sources=[{"title": u, "url": u} for u in cites[:6]])


def register(reg: ToolRegistry, settings=None) -> None:
    reg.register(Tool("browse_page",
                      "Ouvre une page web dans un vrai navigateur invisible (JavaScript compris : réseaux sociaux, "
                      "sites modernes) et en lit le texte ; screenshot=true enregistre une capture. À utiliser quand "
                      "fetch_page renvoie une page vide ou incomplète.",
                      params(["url"], url=s("URL"), screenshot=b("Enregistrer une capture de la page"),
                             max_chars=i("Limite de caractères")),
                      browse_page, Level.SAFE, lambda a: f"Naviguer sur {a.get('url')}", "web"))
    if settings is not None and _key(settings, "perplexity_key", "PERPLEXITY_API_KEY"):
        reg.register(Tool("ask_perplexity",
                          "Recherche approfondie avec Perplexity (service PAYANT, clé fournie par l'utilisateur) : "
                          "réponse sourcée et à jour. Seulement si web_search ne suffit pas.",
                          params(["question"], question=s("Question complète")),
                          ask_perplexity, Level.SAFE, lambda a: f"Perplexity : {a.get('question')}", "web"))
