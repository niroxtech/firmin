import sys

import httpx
import pytest

from firmin.tools.base import ToolContext
from firmin.tools.web import WebClient, extract_text, parse_ddg

DDG_SAMPLE = """<html><body>
<div class="result results_links"><h2 class="result__title">
<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexemple.fr%2Fmarche&amp;rut=abc">Le <b>marché</b> du styling</a></h2>
<a class="result__snippet" href="#">Le marché du <b>personal styling</b> croît de 8 % par an.</a></div>
<div class="result"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Publicité</a></div>
<div class="result"><a class="result__a" href="https://insee.fr/stat">INSEE stats</a>
<div class="result__snippet">Données officielles</div></div>
</body></html>"""


def ctx(sv, actor="chat"):
    return ToolContext(sv, actor=actor)


def test_registry_lists_all_tools(sv):
    names = {t["name"] for t in sv.tools.describe()}
    for expected in ["remember", "recall", "list_dir", "read_file", "write_file", "delete_path", "open_app",
                     "run_command", "web_search", "fetch_page", "save_report", "add_task", "record_decision"]:
        assert expected in names
    schemas = sv.tools.schemas(for_mission=True)
    assert "open_app" not in {s["function"]["name"] for s in schemas}  # pas d'applis en mission autonome


def test_unknown_tool_and_bad_args(sv):
    assert sv.tools.execute("nope", {}, ctx(sv)).status == "error"
    assert sv.tools.execute("read_file", "{pas du json", ctx(sv)).status == "error"
    assert sv.tools.execute("read_file", {}, ctx(sv)).status == "error"  # paramètre requis manquant


def test_files_sandbox(sv, docs):
    (docs / "note.md").write_text("# Plan\nLancer la bêta en mars", encoding="utf-8")
    r = sv.tools.execute("read_file", {"path": str(docs / "note.md")}, ctx(sv))
    assert r.ok and "bêta" in r.output["content"]
    r = sv.tools.execute("read_file", {"path": "/etc/passwd" if sys.platform != "win32" else "C:/Windows/win.ini"}, ctx(sv))
    assert r.status == "denied"
    r = sv.tools.execute("search_files", {"query": "bêta", "content": True}, ctx(sv))
    assert r.ok and any("note.md" in p for p in r.output["results"])
    r = sv.tools.execute("list_dir", {"path": str(docs)}, ctx(sv))
    assert r.output["items"][0]["name"] == "note.md"


def test_write_levels(sv, docs):
    ws = sv.settings.workspace
    r = sv.tools.execute("write_file", {"path": str(ws / "brouillon.md"), "content": "x"}, ctx(sv))
    assert r.ok and r.level == 1                      # espace de travail Firmin : direct
    r = sv.tools.execute("write_file", {"path": str(docs / "rapport.md"), "content": "x"}, ctx(sv))
    assert r.status == "needs_approval" and r.level == 2  # dossier utilisateur : confirmation
    sv.permissions.resolve(r.approval_id, True, "user", "chat")
    r2 = sv.tools.execute("write_file", {"path": str(docs / "rapport.md"), "content": "x"}, ctx(sv), approval_id=r.approval_id)
    assert r2.ok and (docs / "rapport.md").read_text(encoding="utf-8") == "x"
    r3 = sv.tools.execute("write_file", {"path": str(ws / "brouillon.md"), "content": "y", "overwrite": True}, ctx(sv))
    assert r3.status == "needs_approval"              # remplacement : confirmation


def test_delete_is_level3_and_reversible(sv, docs):
    f = docs / "vieux.txt"
    f.write_text("data")
    r = sv.tools.execute("delete_path", {"path": str(f)}, ctx(sv))
    assert r.status == "needs_approval" and r.level == 3 and f.exists()
    sv.permissions.resolve(r.approval_id, True, "user", "ui")
    r = sv.tools.execute("delete_path", {"path": str(f)}, ctx(sv), approval_id=r.approval_id)
    assert r.ok and not f.exists()
    from pathlib import Path
    assert Path(r.output["restorable_from"]).read_text(encoding="utf-8") == "data"


def test_organize_dry_run_then_confirm(sv, docs):
    for n in ["a.pdf", "b.jpg", "c.xyz"]:
        (docs / n).write_text("x")
    r = sv.tools.execute("organize_folder", {"path": str(docs)}, ctx(sv))
    assert r.ok and r.output["dry_run"] and len(r.output["moves"]) == 3
    r = sv.tools.execute("organize_folder", {"path": str(docs), "dry_run": False}, ctx(sv))
    assert r.status == "needs_approval"
    sv.permissions.resolve(r.approval_id, True, "user", "ui")
    r = sv.tools.execute("organize_folder", {"path": str(docs), "dry_run": False}, ctx(sv), approval_id=r.approval_id)
    assert (docs / "Documents" / "a.pdf").exists() and (docs / "Images" / "b.jpg").exists() and (docs / "Autres" / "c.xyz").exists()


def test_open_app_allowlist(sv, launched):
    assert sv.tools.execute("open_app", {"name": "Calculatrice"}, ctx(sv)).ok
    assert launched == ["calc"]
    r = sv.tools.execute("open_app", {"name": "regedit"}, ctx(sv))
    assert r.status == "needs_approval"
    assert sv.tools.execute("open_url", {"url": "file:///etc/passwd"}, ctx(sv)).status == "denied"


def test_run_command_levels(sv):
    r = sv.tools.execute("run_command", {"command": "echo bonjour"}, ctx(sv))
    assert r.status == "needs_approval" and r.level == 2
    sv.permissions.resolve(r.approval_id, True, "user", "chat")
    r = sv.tools.execute("run_command", {"command": "echo bonjour"}, ctx(sv), approval_id=r.approval_id)
    assert r.ok and "bonjour" in r.output["stdout"]
    assert sv.tools.execute("run_command", {"command": "Remove-Item -Recurse x"}, ctx(sv)).level == 3
    r = sv.tools.execute("run_command", {"command": "format C:"}, ctx(sv))
    assert r.status == "denied"
    audit = sv.audit.recent(50)
    assert any(a["tool"] == "run_command" and a["outcome"] == "blocked" for a in audit)


def test_memory_tools_and_project_scope(sv):
    c = ctx(sv)
    assert sv.tools.execute("create_project", {"name": "Atelier"}, c).ok
    sv.tools.execute("record_decision", {"decision": "Abonnement à 19 €", "project": "Atelier"}, c)
    sv.tools.execute("add_task", {"title": "Maquettes", "project": "Atelier"}, c)
    ov = sv.tools.execute("project_overview", {"project": "Atelier"}, c).output
    assert ov["decisions"][0]["status"] == "confirmed" and ov["tasks"][0]["title"] == "Maquettes"
    assert sv.tools.execute("add_task", {"title": "x", "project": "Inconnu"}, c).status == "error"
    r = sv.tools.execute("forget", {"memory_id": ov["decisions"][0]["id"]}, c)
    assert r.status == "needs_approval"                  # suppression mémoire : confirmation


def test_save_report_in_project_folder(sv):
    sv.tools.execute("create_project", {"name": "Alpha"}, ctx(sv))
    r = sv.tools.execute("save_report", {"title": "Synthèse", "content": "Texte", "project": "Alpha"}, ctx(sv))
    assert r.ok and "projets" in r.output["saved"] and r.output["saved"].endswith("Synthèse.md")


def test_parse_ddg_and_extract():
    res = parse_ddg(DDG_SAMPLE)
    assert res[0] == {"title": "Le marché du styling", "url": "https://exemple.fr/marche",
                      "snippet": "Le marché du personal styling croît de 8 % par an."}
    assert len(res) == 2 and res[1]["url"] == "https://insee.fr/stat"
    title, text = extract_text("<html><head><title>T</title><script>x()</script></head><body><nav>menu</nav>"
                               "<h1>Titre</h1><p>Paragraphe &eacute;l&eacute;ment.</p></body></html>")
    assert title == "T" and "## Titre" in text and "Paragraphe élément." in text and "menu" not in text


def test_web_search_fallback_to_wikipedia(sv):
    def handler(request: httpx.Request):
        if "duckduckgo" in request.url.host:
            return httpx.Response(202, text="<html>anomaly</html>")
        return httpx.Response(200, json={"query": {"search": [{"title": "Styliste", "snippet": "<b>Métier</b>"}]}})
    sv.web = WebClient(sv.settings, transport=httpx.MockTransport(handler))
    r = sv.tools.execute("web_search", {"query": "styliste"}, ctx(sv))
    assert r.ok and r.output[0]["url"] == "https://fr.wikipedia.org/wiki/Styliste" and r.sources


def test_fetch_blocks_private_network(sv):
    r = sv.tools.execute("fetch_page", {"url": "http://127.0.0.1:11434/api/tags"}, ctx(sv))
    assert not r.ok and "privée" in r.error


def test_weather_tool_open_meteo(sv):
    import httpx
    from firmin.tools.web import WebClient
    seen = []

    def handler(req: httpx.Request):
        seen.append(req.url.host)
        if "geocoding" in req.url.host:
            assert req.url.params["name"] == "Lyon"
            return httpx.Response(200, json={"results": [{"name": "Lyon", "country": "France",
                                                          "latitude": 45.75, "longitude": 4.85}]})
        return httpx.Response(200, json={
            "current": {"temperature_2m": 7.4, "apparent_temperature": 4.6, "weather_code": 61, "wind_speed_10m": 12.2},
            "daily": {"time": ["2026-12-11", "2026-12-12"], "weather_code": [61, 3], "temperature_2m_max": [9.1, 8],
                      "temperature_2m_min": [3.2, 2], "precipitation_probability_max": [80, 20]}})
    sv.web = WebClient(sv.settings, transport=httpx.MockTransport(handler))
    sv.settings.data["assistant"]["city"] = ""
    r = sv.tools.execute("get_weather", {}, ctx(sv))
    assert not r.ok and "Ville inconnue" in r.error and seen == []          # pas de ville : on la demande
    sv.settings.update_user_config({"assistant": {"city": "Lyon"}})
    from firmin.config import load_settings
    sv.settings = load_settings(sv.settings.home)
    r = sv.tools.execute("get_weather", {}, ctx(sv))
    assert r.ok, r.error
    resume = r.output["resume"]
    assert resume.startswith("À Lyon, il fait 7 degrés, ressenti 5, pluie faible")
    assert "Demain, couvert, entre 2 et 8 degrés, 20 % de risque de pluie." in resume


def test_news_and_wiki_tools(sv):
    import httpx
    from firmin.tools.web import WebClient
    rss = ("<rss><channel><item><title>Grève SNCF lundi - Le Monde</title><link>https://a</link>"
           "<pubDate>Fri, 11 Dec 2026 19:00:00 GMT</pubDate><source url='x'>Le Monde</source></item>"
           "<item><title>Neige en montagne - franceinfo</title><link>https://b</link></item></channel></rss>")

    def handler(req: httpx.Request):
        if req.url.host == "news.google.com":
            return httpx.Response(200, text=rss)
        if req.url.path.endswith("api.php"):
            return httpx.Response(200, json={"query": {"search": [{"title": "Tour Eiffel"}]}})
        assert "Tour_Eiffel" in str(req.url)
        return httpx.Response(200, json={"title": "Tour Eiffel", "extract": "La tour Eiffel est une tour de fer."})
    sv.web = WebClient(sv.settings, transport=httpx.MockTransport(handler))
    r = sv.tools.execute("get_news", {}, ctx(sv))
    assert r.ok and r.output["titres"][0]["source"] == "Le Monde"
    assert r.output["resume"] == "Grève SNCF lundi ; Neige en montagne"
    r = sv.tools.execute("wiki_summary", {"query": "tour eiffel"}, ctx(sv))
    assert r.ok and r.output["resume"].startswith("La tour Eiffel")


def test_weather_picks_town_by_postcode(sv):
    import httpx
    from firmin.tools.web import WebClient

    def handler(req: httpx.Request):
        if "geocoding" in req.url.host:
            assert req.url.params["name"] == "Cluny"
            return httpx.Response(200, json={"results": [
                {"name": "Cluny", "country_code": "FR", "latitude": 49.7, "longitude": 3.2, "postcodes": ["02999"]},
                {"name": "Cluny", "country_code": "FR", "latitude": 49.1, "longitude": 6.1, "postcodes": ["71250"]}]})
        assert req.url.params["latitude"] == "49.1"
        return httpx.Response(200, json={"current": {"temperature_2m": 4, "apparent_temperature": 2,
                                                     "weather_code": 3, "wind_speed_10m": 5}, "daily": {}})
    sv.web = WebClient(sv.settings, transport=httpx.MockTransport(handler))
    r = sv.tools.execute("get_weather", {"city": "Cluny 71250"}, ctx(sv))
    assert r.ok and r.output["resume"].startswith("À Cluny, il fait 4 degrés, ressenti 2, couvert")


def test_open_app_falls_back_to_store_uri(sv, monkeypatch):
    """Bug réel : « mets de la musique » → os.startfile('spotify') introuvable (appli du Store)."""
    monkeypatch.setattr("firmin.tools.system_tools.uri_registered", lambda uri: True)   # Spotify installé ou non
    from firmin.tools.system_tools import open_app
    tried = []

    def launcher(target):
        tried.append(target)
        if not target.endswith(":"):
            raise FileNotFoundError(2, "introuvable", target)
    sv.launcher = launcher
    r = open_app(ctx(sv), "Spotify")
    assert r.ok and tried == ["spotify:"]
    r = open_app(ctx(sv), "monappli")
    assert r.ok and tried[-2:] == ["monappli", "monappli:"]


def test_open_app_never_blocks_and_falls_back_to_web(sv, monkeypatch):
    """Bug réel : os.startfile('spotify:') sans Spotify installé restait bloqué → Firmin figé."""
    import time as _t
    from firmin.tools import system_tools as st
    monkeypatch.setattr(st, "uri_registered", lambda uri: False)
    opened = []
    sv.launcher = lambda target: (opened.append(target), _t.sleep(0.2))
    r = st.open_app(ctx(sv), "spotify")
    assert r.ok and opened == ["https://open.spotify.com/"]
    monkeypatch.setattr(st, "uri_registered", lambda uri: True)
    sv.launcher = lambda target: _t.sleep(30)                     # appel qui ne revient jamais
    t0 = _t.time()
    st._launch(ctx(sv), "spotify:", timeout=0.3)
    assert _t.time() - t0 < 2


def test_open_path_confirms_anything_that_may_run(sv, docs):
    from firmin.tools.system_tools import _level_path
    from firmin.tools.base import ToolContext
    from firmin.security.permissions import Level
    for name, level in (("a.pdf", Level.SAFE), ("a.hta", Level.CONFIRM), ("a.lnk", Level.CONFIRM),
                        ("a.py", Level.CONFIRM), ("sans_extension", Level.CONFIRM)):
        (docs / name).write_text("x")
        assert _level_path(ToolContext(sv), {"path": str(docs / name)}) == level, name


def test_fetch_refuses_redirect_to_local_network(sv):
    import httpx
    import pytest
    from firmin.tools.web import WebClient
    seen = []

    def serve(r):
        seen.append(r.url.host)
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8765/api/settings"})
    with pytest.raises(PermissionError):
        WebClient(sv.settings, transport=httpx.MockTransport(serve)).fetch("https://93.184.216.34/")
    assert seen == ["93.184.216.34"]


def test_cancelled_timer_leaves_the_screen(sv):
    from firmin.tools.base import ToolContext
    shown = {}
    sv.events.persist = lambda k, v: shown.__setitem__(k, v)
    sv.tools.execute("set_timer", {"minutes": 5, "label": "pâtes"}, ToolContext(sv))
    sv.tools.execute("list_timers", {"cancel": "pâtes"}, ToolContext(sv))
    assert shown and all(v is None for v in shown.values())
