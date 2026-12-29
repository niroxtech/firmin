"""Outils du PC : paramètres, minuteurs, alimentation (niveaux), réponses sèches, Store, raccourcis rapides."""
import time

from firmin.core import fastpath
from firmin.security.permissions import Level
from firmin.tools import pc_tools
from firmin.tools.base import ToolContext
from firmin.tools.shortcuts import scan_store_apps
from tests.conftest import tool_call


def test_settings_pages():
    assert pc_tools._settings_uri("bluetooth") == "ms-settings:bluetooth"
    assert pc_tools._settings_uri("paramètres du son") == "ms-settings:sound"
    assert pc_tools._settings_uri("mises à jour") == "ms-settings:windowsupdate"
    assert pc_tools._settings_uri("") == "ms-settings:"
    assert pc_tools._settings_uri("licorne") is None


def test_open_settings_uses_launcher(sv, launched):
    res = sv.tools.execute("open_settings", {"page": "wifi"}, ToolContext(sv))
    assert res.ok and launched == ["ms-settings:network-wifi"]


def test_timer_announces(sv):
    said = []
    sv.events.subscribe(lambda e: e["type"] == "announce" and said.append(e["text"]))
    res = sv.tools.execute("set_timer", {"seconds": 1, "label": "sortir les pâtes"}, ToolContext(sv))
    assert res.ok
    assert sv.tools.execute("list_timers", {}, ToolContext(sv)).output[0]["pour"] == "sortir les pâtes"
    end = time.time() + 3
    while not said and time.time() < end:
        time.sleep(0.05)
    assert said == ["Monsieur, sortir les pâtes."]


def test_power_levels(sv):
    tool = sv.tools.get("power") if hasattr(sv.tools, "get") else sv.tools.tools["power"]
    ctx = ToolContext(sv)
    assert tool.level_for(ctx, {"action": "lock"}) == Level.SAFE
    assert tool.level_for(ctx, {"action": "shutdown"}) == Level.CONFIRM
    res = sv.tools.execute("power", {"action": "shutdown"}, ctx)
    assert res.status == "needs_approval"               # jamais d'arrêt sans confirmation


def test_store_apps_parsed():
    out = scan_store_apps(lambda: '[{"Name":"WhatsApp","AppID":"5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"},'
                                  '{"Name":"Chrome","AppID":"C:\\\\chrome.exe"}]')
    assert [a.name for a in out] == ["WhatsApp"] and out[0].path.startswith("shell:AppsFolder\\")


def test_fast_timer_and_settings(sv, fake_ollama, launched):
    sv.settings.data["assistant"]["fast_answers"] = True
    r = sv.assistant.respond("mets un minuteur de 10 minutes pour les pâtes", voice=True)
    assert fake_ollama.calls == [] and r.reply.startswith("Très bien, Monsieur.")
    assert r.tool_calls[0]["name"] == "set_timer" and r.tool_calls[0]["args"]["label"] == "les pâtes"
    sv.tools.execute("list_timers", {"cancel": "tous"}, ToolContext(sv))
    r = sv.assistant.respond("ouvre les paramètres bluetooth", voice=True)
    assert launched[-1] == "ms-settings:bluetooth" and fake_ollama.calls == []


def test_action_reply_is_short_without_explanation(sv, fake_ollama, launched):
    def handler(model, messages, tools, fmt):
        if messages[-1]["role"] == "user":
            return {"content": "", "tool_calls": [tool_call("open_settings", page="son")]}
        return {"content": "Très bien. Les paramètres de son permettent de régler vos périphériques audio."}
    fake_ollama.handler = handler
    r = sv.assistant.respond("règle le son", voice=True)
    assert r.reply in fastpath.OK and len(fake_ollama.calls) == 1        # pas de 2e passage par le modèle
    fake_ollama.calls.clear()
    r = sv.assistant.respond("c'est quoi les paramètres de son ?", voice=True)
    assert "périphériques" in r.reply                                     # demandé : il explique


def test_open_chat_never_sends(sv, launched):
    ctx = ToolContext(sv)
    assert sv.tools.execute("open_chat", {"app": "telegram", "contact": "@camille_test", "text": "salut"}, ctx).ok
    assert launched[-1] == "tg://resolve?domain=camille_test&text=salut"
    sv.tools.execute("open_chat", {"app": "WhatsApp", "contact": "+33 6 12 34 56 78", "text": "ok"}, ctx)
    assert launched[-1] == "whatsapp://send?phone=33612345678&text=ok"


def test_open_phrasings_and_path_fallback(sv, fake_ollama, launched):
    from firmin.tools.shortcuts import Shortcut, ShortcutIndex
    ix = ShortcutIndex(dirs=[], bookmarks=[], folders=[])
    ix._at, ix.items = time.monotonic(), [Shortcut("Photos Hub", "C:/x/Photos Hub.lnk", True, "app", "Sites en appli")]
    sv.shortcuts = ix
    sv.settings.data["assistant"]["fast_answers"] = True
    sv.settings.data["security"]["open_any_app"] = True
    r = sv.assistant.respond("Ouvre mon photo hub s'il te plait.", voice=True)
    assert fake_ollama.calls == [] and launched[-1] == "C:/x/Photos Hub.lnk" and r.reply in fastpath.OK
    launched.clear()
    res = sv.tools.execute("open_path", {"path": "photo hub"}, ToolContext(sv))   # le modèle se trompe d'outil
    assert res.ok and launched == ["C:/x/Photos Hub.lnk"]
