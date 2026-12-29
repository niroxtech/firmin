"""Une fenêtre (carte) sur l'écran de Firmin pour chaque demande, adaptée à ce qui a été demandé."""
from firmin.core import cards
from firmin.tools.base import ToolResult

from .conftest import tool_call
from .test_fastpath import _enable, _web


def _shown(sv):
    out = []
    sv.events.subscribe(lambda e: e["type"] == "display" and out.append(e))
    return out


def test_weather_fastpath_shows_weather_card(sv, fake_ollama):
    _enable(sv)
    _web(sv, [])
    shown = _shown(sv)
    sv.assistant.respond("Firmin, quel temps fait-il ?", voice=True)
    assert fake_ollama.calls == []
    assert len(shown) == 1
    c = shown[0]
    assert c["kind"] == "weather" and c["title"] == "Cluny" and c["value"] == "4°" and c["icon"] == "cloud"
    assert "Couvert" in c["detail"] and "1° / 6°" in c["detail"]


def test_time_fastpath_shows_clock(sv, fake_ollama):
    _enable(sv)
    shown = _shown(sv)
    sv.assistant.respond("quelle heure est-il ?", voice=True)
    assert shown and shown[0]["kind"] == "time" and shown[0]["icon"] == "clock" and ":" in shown[0]["value"]


def test_model_answer_without_tool_shows_generic_summary(sv, fake_ollama):
    fake_ollama.handler = lambda m, msgs, t, f: {
        "content": "Un trou noir est une région où la gravité empêche même la lumière de s'échapper. Voilà."}
    shown = _shown(sv)
    sv.assistant.respond("Firmin, c'est quoi un trou noir ?", voice=True)
    assert len(shown) == 1
    c = shown[0]
    assert c["kind"] == "generic" and c["title"] == "C'est quoi un trou noir"
    assert c["detail"].startswith("Un trou noir est une région")


def test_model_tool_call_shows_tool_card(sv, fake_ollama):
    state = {"n": 0}

    def handler(m, msgs, tools, f):
        state["n"] += 1
        if state["n"] == 1:
            return {"content": "", "tool_calls": [tool_call("set_timer", minutes=5, label="les pâtes")]}
        return {"content": "C'est parti pour 5 minutes."}
    fake_ollama.handler = handler
    shown = _shown(sv)
    from firmin.tools import pc_tools
    try:
        sv.assistant.respond("mets un minuteur de 5 minutes pour les pâtes", voice=False)
    finally:                                    # pas de minuteur qui traîne pour les autres tests
        for t, _end, _label in list(pc_tools._timers.values()):
            t.cancel()
        pc_tools._timers.clear()
    assert shown[-1]["kind"] == "timer" and shown[-1]["value"] == "05:00" and shown[-1]["title"] == "les pâtes"
    assert shown[-1]["until"] > 0


def test_show_on_screen_is_not_doubled(sv, fake_ollama):
    state = {"n": 0}

    def handler(m, msgs, tools, f):
        state["n"] += 1
        if state["n"] == 1:
            return {"content": "", "tool_calls": [tool_call("show_on_screen", title="Test", value="42")]}
        return {"content": "Affiché."}
    fake_ollama.handler = handler
    shown = _shown(sv)
    sv.assistant.respond("affiche 42", voice=False)
    assert len(shown) == 1 and shown[0]["value"] == "42"


def test_cards_can_be_disabled(sv, fake_ollama):
    sv.settings.data.setdefault("ui", {})["cards"] = False
    shown = _shown(sv)
    sv.assistant.respond("bonjour", voice=True)
    assert shown == []


def test_build_templates():
    news = ToolResult(True, {"sujet": "à la une", "titres": [{"titre": "A - Le Monde"}, {"titre": "B"}, {"titre": "C"},
                                                              {"titre": "D"}]})
    c = cards.build("les infos", "Voici.", [("get_news", {}, news)])
    assert c["kind"] == "news" and c["items"] == ["A", "B", "C", "D"]          # la fenêtre montre tout
    wiki = ToolResult(True, {"titre": "Paris", "resume": "Paris est la capitale de la France. Elle compte beaucoup."})
    assert cards.build("paris", "", [("wiki_summary", {"query": "paris"}, wiki)])["kind"] == "wiki"
    vol = cards.build("monte le son", "Bien.", [("media_control", {"action": "volume_up"}, ToolResult(True, "ok"))])
    assert vol["kind"] == "volume" and vol["bar"] > 0.5
    app = cards.build("ouvre discord", "Bien.", [("open_app", {"name": "discord"}, ToolResult(True, "ok"))])
    assert app["kind"] == "app" and app["value"] == "Discord"
    wait = ToolResult(False, error="Confirmation requise", status="needs_approval", approval_id=3)
    conf = cards.build("éteins le PC", "Je dois éteindre le PC. Vous confirmez ?", [("power", {}, wait)])
    assert conf["kind"] == "confirm" and conf["value"] == "Oui ou non ?"
    assert cards.build("x", "", []) is None
    assert cards.title_from("Firmin, mets de la musique s'il te plaît ?") == "Mets de la musique"
