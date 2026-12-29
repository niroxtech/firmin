import json

import httpx
import pytest

from firmin.tools import ToolRegistry, register_all
from firmin.tools import browser
from firmin.tools.base import ToolContext
from firmin.tools.web import WebClient


def _client(sv, handler):
    sv.web = WebClient(sv.settings, transport=httpx.MockTransport(handler))


def test_perplexity_tool_only_with_key(sv, monkeypatch):
    monkeypatch.delenv("PERPLEXITY_API_KEY", raising=False)
    assert "ask_perplexity" not in sv.tools.tools
    assert "browse_page" in sv.tools.tools
    sv.settings.data["web"]["perplexity_key"] = "cle-test"
    reg = register_all(ToolRegistry(sv.permissions, sv.audit), sv.settings)
    assert "ask_perplexity" in reg.tools


def test_browse_without_playwright_uses_firecrawl_only_with_key(sv, monkeypatch):
    monkeypatch.setattr(browser, "playwright_available", lambda: False)
    monkeypatch.setattr(browser, "_is_public_host", lambda u: True)
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="pip install playwright"):
        browser.render_page(sv, "https://exemple.fr/")
    seen = []

    def handler(req):
        seen.append((str(req.url), req.headers.get("authorization"), json.loads(req.content)))
        return httpx.Response(200, json={"data": {"markdown": "# Bonjour\nContenu rendu",
                                                  "metadata": {"title": "Exemple", "sourceURL": "https://exemple.fr/"}}})
    _client(sv, handler)
    sv.settings.data["web"]["firecrawl_key"] = "fc-test"
    page = browser.render_page(sv, "https://exemple.fr/")
    assert page["via"] == "firecrawl" and "Contenu rendu" in page["content"] and page["title"] == "Exemple"
    assert seen[0][0].endswith("/v2/scrape") and seen[0][1] == "Bearer fc-test"


def test_browse_refuses_local_addresses(sv):
    with pytest.raises(PermissionError):
        browser.render_page(sv, "http://127.0.0.1:8765/")


def test_fetch_page_falls_back_to_rendered_page(sv, monkeypatch):
    from firmin.tools import web
    _client(sv, lambda req: httpx.Response(200, headers={"content-type": "text/html"},
                                           text="<html><title>App</title><body><div id=root></div></body></html>"))
    monkeypatch.setattr(web, "_is_public_host", lambda u: True)
    monkeypatch.setattr(browser, "render_page", lambda services, url, n=12000, **k: {
        "url": url, "title": "App", "content": "Texte affiché par JavaScript " * 20, "via": "playwright"})
    res = web.fetch_page(ToolContext(sv), "https://app.exemple.fr/")
    assert res.ok and res.output["via"] == "playwright"
