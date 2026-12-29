"""Réponses instantanées (météo, heure, date) sans passer par le modèle."""
import datetime as dt
import time

import httpx

from firmin.core import fastpath
from firmin.tools.base import ToolContext
from firmin.tools.web import WebClient

FORECAST = {"current": {"temperature_2m": 4.2, "apparent_temperature": 1.1, "weather_code": 3, "wind_speed_10m": 9},
            "daily": {"time": ["2026-12-11", "2026-12-12", "2026-12-13"], "weather_code": [3, 61, 0],
                      "temperature_2m_max": [6, 8, 5], "temperature_2m_min": [1, 3, -1],
                      "precipitation_probability_max": [10, 70, 0]}}


def _web(sv, calls):
    def handler(req: httpx.Request):
        calls.append(req.url.host)
        if "geocoding" in req.url.host:
            return httpx.Response(200, json={"results": [{"name": "Cluny", "country": "France", "country_code": "FR",
                                                          "postcodes": ["71250"], "latitude": 49.1,
                                                          "longitude": 6.1}]})
        return httpx.Response(200, json=FORECAST)
    sv.web = WebClient(sv.settings, transport=httpx.MockTransport(handler))


def _enable(sv):
    sv.settings.data["assistant"]["fast_answers"] = True
    sv.settings.data["assistant"]["city"] = "Cluny 71250"


def test_weather_answered_directly_without_llm_and_cached(sv, fake_ollama):
    _enable(sv)
    calls = []
    _web(sv, calls)
    spoken = []
    r = sv.assistant.respond("Firmin quelle est la météo ?", voice=True, on_token=spoken.append)
    assert fake_ollama.calls == []                                   # aucun aller-retour avec le modèle
    assert r.reply == "4 degrés à Cluny, couvert. Entre 1 et 6 aujourd'hui."      # court et clair
    assert spoken == [r.reply]
    assert r.tool_calls[0]["name"] == "get_weather"
    n = len(calls)
    r2 = sv.assistant.respond("il va pleuvoir demain ?", voice=True)
    assert len(calls) == n                                            # servi depuis le cache : instantané
    assert r2.reply == "Demain à Cluny, pluie faible, entre 3 et 8 degrés, 70 % de risque de pluie."


def test_weather_failure_falls_back_to_model(sv, fake_ollama):
    _enable(sv)
    sv.web = WebClient(sv.settings, transport=httpx.MockTransport(lambda req: httpx.Response(503)))
    sv.assistant.respond("quel temps fait-il ?", voice=True)
    assert len(fake_ollama.calls) >= 1


def test_time_date_and_non_matches(sv):
    _enable(sv)
    ctx = ToolContext(sv, actor="voice")
    now = dt.datetime(2026, 12, 11, 21, 5)
    assert fastpath.answer("Firmin, quelle heure est-il ?", ctx, now)[0] == "Il est 21 heures 5."
    assert fastpath.answer("on est quel jour ?", ctx, now)[0] == "Nous sommes le vendredi 11 décembre 2026."
    assert fastpath.answer("quelle est la température du processeur ?", ctx, now) is None
    assert fastpath.answer("raconte-moi une blague", ctx, now) is None


def test_city_extraction():
    assert fastpath._city("quelle est la météo à Lyon ?") == "Lyon"
    assert fastpath._city("météo sur Lyon demain") == "Lyon"
    assert fastpath._city("quel temps fait-il ?") == ""


def test_time_variants_from_whisper(sv):
    _enable(sv)
    ctx = ToolContext(sv, actor="voice")
    now = dt.datetime(2026, 12, 11, 22, 33)
    for t in ["quel heure est-il ?", "Il est quelle heure ?", "Firmin, l'heure ?", "donne-moi l'heure"]:
        assert fastpath.answer(t, ctx, now)[0] == "Il est 22 heures 33.", t


def test_music_open_and_volume_are_instant(sv, fake_ollama, monkeypatch):
    monkeypatch.setattr("firmin.tools.system_tools.uri_registered", lambda uri: True)   # Spotify installé ou non
    _enable(sv)
    monkeypatch.setattr(fastpath, "_spotify_running", lambda: False)
    sv.settings.data["assistant"]["music_autoplay_s"] = 0.05
    launched, keys = [], []
    sv.launcher = launched.append
    sv.media_key = keys.append
    r = sv.assistant.respond("Firmin mets de la musique calme et baisse un peu le volume", voice=True)
    assert fake_ollama.calls == [] and launched == ["spotify:"]
    assert keys[:5] == [0xAE] * 5 and r.reply in fastpath.OK
    time.sleep(0.2)
    assert keys[5] == 0xB3                                       # lecture lancée une fois Spotify ouvert
    monkeypatch.setattr(fastpath, "_spotify_running", lambda: True)
    r = sv.assistant.respond("mets de la musique", voice=True)
    assert keys[-1] == 0xB3 and r.reply in fastpath.OK
    r = sv.assistant.respond("ouvre la calculatrice", voice=True)
    assert launched[-1] == "calc" and r.reply in fastpath.OK
    r = sv.assistant.respond("musique suivante", voice=True)
    assert keys[-1] == 0xB0 and fake_ollama.calls == []


def test_slang_is_understood(sv, fake_ollama, monkeypatch):
    """Langage de jeune / SMS : « wesh firmin mets du son stp », « vzy baisse le son », « zappe »."""
    monkeypatch.setattr("firmin.tools.system_tools.uri_registered", lambda uri: True)   # Spotify installé ou non
    _enable(sv)
    monkeypatch.setattr(fastpath, "_spotify_running", lambda: False)
    sv.settings.data["assistant"]["music_autoplay_s"] = 60
    launched, keys = [], []
    sv.launcher = launched.append
    sv.media_key = keys.append
    sv.assistant.respond("wesh firmin mets du son stp", voice=True)
    assert launched == ["spotify:"]
    sv.assistant.respond("Firmin vzy baisse le son", voice=True)
    assert keys[-1] == 0xAE
    sv.assistant.respond("firmin zappe", voice=True)
    assert keys[-1] == 0xB0
    sv.assistant.respond("tu peux mettre de la musique ?", voice=True)
    assert launched == ["spotify:", "spotify:"] and fake_ollama.calls == []


def test_instant_answer_not_blocked_by_slow_model_turn(sv, fake_ollama):
    """Régression : « quelle heure ? » attendait 50 s derrière une question longue encore chez le modèle."""
    _enable(sv)
    sv.assistant._lock.acquire()               # un tour précédent occupe le modèle
    try:
        t0 = time.monotonic()
        r = sv.assistant.respond("quelle heure est-il ?", voice=True)
        assert r.reply.startswith("Il est") and time.monotonic() - t0 < 3
        assert sv.assistant._cancel.is_set()     # l'ancienne demande est abandonnée
        assert fake_ollama.calls == []
    finally:
        sv.assistant._lock.release()


def test_remember_is_instant_and_short(sv, fake_ollama):
    _enable(sv)
    r = sv.assistant.respond("Firmin, retiens que mon client camille paie le 5 du mois", voice=True)
    assert fake_ollama.calls == [] and r.reply in fastpath.NOTED
    assert "importance" not in r.reply
    assert any("camille paie le 5" in m["content"] for m in sv.store.list_memories())


def test_show_weather_card(sv, fake_ollama):
    _enable(sv)
    _web(sv, [])
    shown = []
    sv.events.subscribe(lambda e: e["type"] == "display" and shown.append(e))
    r = sv.assistant.respond("affiche moi la météo", voice=True)
    assert fake_ollama.calls == [] and r.reply.startswith("4 degrés à Cluny")
    assert shown[0]["title"] == "Cluny" and shown[0]["value"] == "4°" and shown[0]["icon"] == "cloud"
    sv.assistant.respond("montre moi la météo de demain", voice=True)
    assert shown[1]["value"] == "3° / 8°" and shown[1]["icon"] == "rain"


def test_show_weather_infinitive(sv, fake_ollama):
    _enable(sv)
    _web(sv, [])
    shown = []
    sv.events.subscribe(lambda e: e["type"] == "display" and shown.append(e))
    sv.assistant.respond("Tu peux m'afficher la météo ?", voice=True)
    sv.assistant.respond("tu peux me montrer la météo", voice=True)
    sv.assistant.respond("quel temps fait-il ?", voice=True)
    assert len(shown) == 3                      # une fenêtre pour chaque demande, même sans « affiche »
    assert all(e["kind"] == "weather" and e["title"] == "Cluny" for e in shown)


def test_weather_day_is_understood():
    """« Qu'elle t'en fait-il demain ? » partait au modèle ; tous les jours compris."""
    import datetime as dt
    from firmin.core.slang import normalize
    assert fastpath.WEATHER.search(normalize("Qu'elle t'en fait-il demain ?"))
    wed = dt.date(2026, 12, 16)
    assert fastpath.weather_day("quel temps demain", wed)[:2] == (1, "")
    assert fastpath.weather_day("météo après demain", wed)[:2] == (2, "")
    assert fastpath.weather_day("il va pleuvoir ce soir ?", wed)[:2] == (0, "soir")
    assert fastpath.weather_day("météo ce week-end", wed)[0] == 3
    assert fastpath.weather_day("météo vendredi", wed)[0] == 2
    assert fastpath.weather_day("météo dans 3 jours", wed)[0] == 3
    assert fastpath.weather_day("demain matin", wed) == (1, "matin", "demain matin")
    assert fastpath._city("quel temps fait-il à Lundi") == ""
