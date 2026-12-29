"""Spotify piloté directement (API, PKCE) et fenêtre « en lecture » qui reste tant que la musique joue."""
import json
import time

import httpx

from firmin.core import nowplaying
from firmin.tools import spotify
from firmin.tools.base import ToolContext, ToolRegistry


class FakeSpotifyApi:
    def __init__(self):
        self.calls = []
        self.devices = [{"id": "pc1", "name": "SALON-PC", "type": "Computer", "is_active": False}]
        self.active = False
        self.playing = None
        self.on = None                  # appareil sur lequel ça joue vraiment
        self.dead = set()               # appareils qui acceptent la commande mais ne jouent pas

    def __call__(self, req: httpx.Request):
        path, method = req.url.path, req.method
        body = json.loads(req.content) if req.content else None
        self.calls.append((method, path, dict(req.url.params), body))
        if path.endswith("/api/token"):
            return httpx.Response(200, json={"access_token": "neuf", "expires_in": 3600})
        if path == "/v1/me/player/devices":
            return httpx.Response(200, json={"devices": self.devices})
        if path == "/v1/search":
            return httpx.Response(200, json={
                "artists": {"items": [{"name": "Daft Punk", "uri": "spotify:artist:dp"}]},
                "tracks": {"items": [{"name": "Get Lucky", "uri": "spotify:track:gl", "artists": [{"name": "Daft Punk"}]}]},
                "playlists": {"items": []}})
        if path == "/v1/me/playlists":
            return httpx.Response(200, json={"items": [{"name": "Chill 🌙", "id": "p1", "uri": "spotify:playlist:p1"}]})
        if path == "/v1/me/player/currently-playing":
            if not self.playing:
                return httpx.Response(204)
            return httpx.Response(200, json={"is_playing": True, "progress_ms": 30000, "item": {
                "name": self.playing, "duration_ms": 200000, "artists": [{"name": "Daft Punk"}],
                "album": {"name": "RAM", "images": [{"url": "https://i.scdn.co/big"}, {"url": "https://i.scdn.co/small"}]}}})
        if path == "/v1/me/player" and method == "GET":
            if not self.on and not self.playing:
                return httpx.Response(204)
            if not self.on:                     # comme la vraie API : /me/player donne aussi le morceau
                return httpx.Response(200, json={"is_playing": True, "progress_ms": 30000, "device": {
                    "name": "Chrome", "volume_percent": (self.devices or [{}])[0].get("volume_percent")}, "item": {
                    "name": self.playing, "duration_ms": 200000, "artists": [{"name": "Daft Punk"}],
                    "album": {"images": [{"url": "https://i.scdn.co/big"}, {"url": "https://i.scdn.co/small"}]}}})
            return httpx.Response(200, json={"is_playing": True, "device": {"id": self.on}})
        if path.startswith("/v1/me/player/"):
            if not self.active and "device_id" not in req.url.params:
                return httpx.Response(404, json={"error": {"status": 404, "reason": "NO_ACTIVE_DEVICE"}})
            self.active = True
            if path == "/v1/me/player/play" and req.url.params.get("device_id") not in self.dead:
                self.on = req.url.params.get("device_id") or self.on or "pc1"
            return httpx.Response(204)
        return httpx.Response(404)


def _sp(sv, api):
    sv.settings.data.setdefault("spotify", {})["client_id"] = "a" * 32
    sp = spotify.Spotify(sv.settings, http=httpx.Client(transport=httpx.MockTransport(api)))
    sp.token_file.write_text(json.dumps({"access_token": "x", "refresh_token": "r", "expires_at": time.time() + 999}),
                             encoding="utf-8")
    sp.verify_s = 0
    spotify._instance = sp
    return sp


def test_play_query_picks_device_and_transfers(sv):
    api = FakeSpotifyApi()
    sp = _sp(sv, api)
    assert sp.play_query("Daft Punk") == "Daft Punk"            # nom exact d'artiste : tout l'artiste
    plays = [c for c in api.calls if c[1] == "/v1/me/player/play"]
    assert plays[0][2] == {} and plays[-1][2] == {"device_id": "pc1"}   # aucun lecteur actif → celui du PC
    assert plays[-1][3] == {"context_uri": "spotify:artist:dp"}
    assert sp.play_query("ma playlist chill") == "la playlist Chill 🌙"
    assert sp.play_query("get lucky") == "Get Lucky de Daft Punk"
    assert [c for c in api.calls if c[1] == "/v1/me/player/play"][-1][3] == {"uris": ["spotify:track:gl"]}


def test_no_device_message(sv):
    api = FakeSpotifyApi()
    api.devices = []
    sp = _sp(sv, api)
    reg = ToolRegistry(sv.permissions, sv.audit)
    spotify.register(reg)
    res = reg.execute("spotify", {"action": "play", "query": "Daft Punk"}, ToolContext(sv))
    assert not res.ok and "open.spotify.com" in res.error
    assert sp.connected


def test_current_and_nowplaying_card(sv):
    api = FakeSpotifyApi()
    sp = _sp(sv, api)
    assert sp.current() is None
    api.playing = "Get Lucky"
    cur = sp.current()
    assert cur["title"] == "Get Lucky" and cur["cover"] == "https://i.scdn.co/small" and cur["duration_ms"] == 200000
    card = nowplaying.card_from({**cur, "source_label": "Spotify"})
    assert card["value"] == "Get Lucky" and card["detail"] == "Daft Punk" and card["title"] == "En lecture · Spotify"
    assert card["cover"] and card["progress_ms"] == 30000


def test_nowplaying_persists_and_clears(sv, monkeypatch):
    persisted = []
    sv.events.subscribe(lambda e: e["type"] == "persist" and persisted.append(e))
    npl = nowplaying.NowPlaying(sv)
    monkeypatch.setattr(npl, "_spotify", lambda: None)
    npl._windows = {"playing": True, "title": "Lo-fi beats", "artist": "", "source": "Chrome"}
    npl.tick()
    npl.tick()                                                   # même morceau : rien de renvoyé
    assert len(persisted) == 1 and persisted[0]["card"]["title"] == "En lecture · Navigateur"
    assert sv.events.persistent_cards()["music"]["value"] == "Lo-fi beats"
    npl._windows = {"playing": True, "title": "Autre morceau", "artist": "X", "source": "Spotify.exe"}
    npl.tick()
    assert persisted[-1]["card"]["value"] == "Autre morceau"     # morceau suivant : la fenêtre se met à jour
    npl._windows = {"playing": False, "title": "Autre morceau", "source": "Spotify.exe"}
    npl.tick()
    assert persisted[-1]["card"] is None and "music" not in sv.events.persistent_cards()   # pause : elle part


def test_timer_card_stays_until_the_end(sv):
    from firmin.tools import pc_tools
    seen = []
    sv.events.subscribe(lambda e: e["type"] == "persist" and seen.append(e))
    res = sv.tools.execute("set_timer", {"seconds": 1, "label": "thé"}, ToolContext(sv))
    assert res.ok and seen[0]["card"]["kind"] == "timer" and seen[0]["card"]["title"] == "thé"
    end = time.time() + 3
    while len(seen) < 2 and time.time() < end:
        time.sleep(0.05)
    assert seen[-1]["card"] is None                              # minuteur fini : la fenêtre part
    pc_tools._timers.clear()


def test_music_request_goes_through_spotify_when_linked(sv, fake_ollama, monkeypatch):
    from firmin.core import fastpath
    sv.settings.data["assistant"]["fast_answers"] = True
    api = FakeSpotifyApi()
    _sp(sv, api)
    spotify.register(sv.tools)
    shown = []
    sv.events.subscribe(lambda e: e["type"] == "display" and shown.append(e))
    r = sv.assistant.respond("Firmin, mets de la musique de Daft Punk", voice=True)
    assert fake_ollama.calls == [] and r.reply == "Je lance Daft Punk."
    assert shown[-1]["kind"] == "music" and shown[-1]["value"] == "Daft Punk"
    api.playing = "Get Lucky"
    sv.assistant.respond("musique suivante", voice=True)
    assert api.calls[-1][1] == "/v1/me/player/next"
    sv.assistant.respond("mets en pause", voice=True)
    assert api.calls[-1][1] == "/v1/me/player/pause"
    monkeypatch.setattr(fastpath, "_spotify_running", lambda: False)


def test_hello_resends_persistent_cards(sv):
    sv.events.persist("music", {"kind": "nowplaying", "value": "X"})
    sv.events.persist("music", {"kind": "nowplaying", "value": "X"})     # identique : pas de doublon
    assert sv.events.persistent_cards() == {"music": {"kind": "nowplaying", "value": "X"}}
    sv.events.persist("music", None)
    assert sv.events.persistent_cards() == {}


def test_own_playlist_never_plays_random_track(sv):
    import pytest
    api = FakeSpotifyApi()
    sp = _sp(sv, api)
    with pytest.raises(spotify.SpotifyError) as e:       # ni à vous ni publique : il le dit, ne joue rien
        sp.play_query("ma playlist travail")
    assert "Chill 🌙" in str(e.value)
    assert all(c[2].get("type") == "playlist" for c in api.calls if c[1] == "/v1/search")
    assert not [c for c in api.calls if c[1] == "/v1/me/player/play"]
    assert sp.play_query("ma playlist chil") == "la playlist Chill 🌙"


def test_fuzzy_playlist_names():
    from firmin.core.fastpath import _match_playlist as m
    pls = [{"name": n} for n in ["CHΛLET", "Mix", "Running ", "Travail 💼"]]
    assert m("travaille", pls)["name"] == "Travail 💼"
    assert m("chalet", pls)["name"] == "CHΛLET"
    assert m("running", pls)["name"] == "Running "
    assert m("chill", pls) is None


def test_liked_songs(sv):
    api = FakeSpotifyApi()
    orig = api.__call__

    def handler(req):
        if req.url.path == "/v1/me/tracks" and req.method == "GET":
            return httpx.Response(200, json={"items": [{"track": {"uri": "spotify:track:a"}},
                                                       {"track": {"uri": "spotify:track:b"}}]})
        return orig(req)
    sp = _sp(sv, handler)
    assert sp.play_query("mes titres likés") == "vos titres likés"
    assert [c for c in api.calls if c[1] == "/v1/me/player/play"][-1][3] == {"uris": ["spotify:track:a", "spotify:track:b"]}


def test_stop_music_pauses_spotify(sv):
    from firmin.core import fastpath
    api = FakeSpotifyApi()
    api.active = True
    _sp(sv, api)
    reg = ToolRegistry(sv.permissions, sv.audit)
    spotify.register(reg)
    from firmin.tools import system_tools
    system_tools.register(reg)
    sv.tools = reg
    sv.settings.data["assistant"]["fast_answers"] = True
    ctx = ToolContext(sv)
    for phrase in ("Coupe la musique !", "Stop la musique !", "mets la musique en pause"):
        api.calls.clear()
        _reply, call = fastpath.answer(phrase, ctx)
        assert call["name"] == "spotify" and call["args"] == {"action": "pause"}, phrase
        assert ("PUT", "/v1/me/player/pause") in [(c[0], c[1]) for c in api.calls]
    # le modèle qui appelle media_control « pause » (action inconnue avant) passe par Spotify
    api.calls.clear()
    res = reg.execute("media_control", {"action": "pause"}, ctx)
    assert res.ok and ("PUT", "/v1/me/player/pause") in [(c[0], c[1]) for c in api.calls]


def test_music_duck_lowers_and_restores(sv):
    from firmin.core.musicduck import MusicDuck
    api = FakeSpotifyApi()
    api.active, api.playing = True, "Get Lucky"
    api.devices = [{"id": "pc1", "name": "Chrome", "type": "Computer", "is_active": True, "supports_volume": True,
                    "volume_percent": 80}]
    orig = api.__call__

    def handler(req):
        if req.url.path == "/v1/me/player/volume":
            api.devices[0]["volume_percent"] = int(req.url.params["volume_percent"])
        return orig(req)
    _sp(sv, handler)
    reg = ToolRegistry(sv.permissions, sv.audit)
    spotify.register(reg)
    sv.tools = reg
    rebased = []
    sv.voice = type("V", (), {"vad": type("A", (), {"rebase": lambda self: rebased.append(1)})()})()
    d = MusicDuck(sv)
    d.duck()
    assert api.devices[0]["volume_percent"] == 12                 # 15 % du volume : on entend votre fin de phrase
    assert rebased                                                 # le seuil d'écoute se recale après la baisse
    d.restore()
    assert api.devices[0]["volume_percent"] == 80
    d.duck()
    api.devices[0]["volume_percent"] = 35          # « mets le volume à 35 » pendant la commande : on n'y touche plus
    d.restore()
    assert api.devices[0]["volume_percent"] == 35
    api.devices[0]["volume_percent"] = 8                           # déjà bas : courte pause puis reprise
    d.duck()
    assert d.paused and any(c[1] == "/v1/me/player/pause" for c in api.calls)
    d.restore()
    assert not d.paused and any(c[1] == "/v1/me/player/play" for c in api.calls)
    sv.voice = None


def test_preferred_speaker_gets_the_music(sv):
    api = FakeSpotifyApi()
    api.devices = [{"id": "pc1", "name": "Web Player (Chrome)", "type": "Computer", "is_active": True,
                    "volume_percent": 40},
                   {"id": "echo", "name": "Firmin bureau", "type": "Speaker", "is_active": False, "volume_percent": 0,
                    "supports_volume": True}]
    sv.settings.data.setdefault("spotify", {})["device"] = "Firmin bureau"
    sp = _sp(sv, api)
    sp.play_query("Daft Punk")
    plays = [c for c in api.calls if c[1] == "/v1/me/player/play"]
    assert plays[-1][2] == {"device_id": "echo"}
    vols = [c for c in api.calls if c[1] == "/v1/me/player/volume"]
    assert vols and vols[-1][2] == {"volume_percent": "50", "device_id": "echo"}   # remonté de 0 à 50 %
    reg = ToolRegistry(sv.permissions, sv.audit)
    spotify.register(reg)
    res = reg.execute("spotify", {"action": "play", "query": "Daft Punk"}, ToolContext(sv))
    assert "sur Firmin bureau" in res.output["message"]
    # Echo éteint : il le dit et joue sur le lecteur ouvert
    api.devices = api.devices[:1]
    res = reg.execute("spotify", {"action": "play", "query": "Daft Punk"}, ToolContext(sv))
    assert res.ok and "pas disponible" in res.output["message"]


def test_only_own_playlists_and_aliases(sv):
    import pytest
    api = FakeSpotifyApi()
    sp = _sp(sv, api)
    with pytest.raises(spotify.SpotifyError) as e:
        sp.play_query("ma playlist travaille")
    assert "Vous avez : Chill" in str(e.value) and not [c for c in api.calls if c[1] == "/v1/search"]
    sv.settings.data["spotify"]["playlist_aliases"] = {"chill": "Chill"}
    sv.settings.data["spotify"]["playlist_aliases"] = {"travail": "chill"}
    assert sp.play_query("ma playlist travail") == "la playlist Chill 🌙"


def test_track_continues_with_album_and_autoplay(sv):
    api = FakeSpotifyApi()
    orig = api.__call__

    def handler(req):
        if req.url.path == "/v1/search":
            api.calls.append(("GET", "/v1/search", dict(req.url.params), None))
            return httpx.Response(200, json={"artists": {"items": []}, "playlists": {"items": []}, "tracks": {"items": [
                {"name": "Get Lucky", "uri": "spotify:track:gl", "album": {"uri": "spotify:album:ram"},
                 "artists": [{"name": "Daft Punk"}]}]}})
        return orig(req)
    sp = _sp(sv, handler)
    sp.play_query("get lucky")
    assert [c for c in api.calls if c[1] == "/v1/me/player/play"][-1][3] == {
        "context_uri": "spotify:album:ram", "offset": {"uri": "spotify:track:gl"}}
    np = nowplaying.NowPlaying(sv)
    np.every = 3
    np._spotify = lambda: sp
    last = {"playing": True, "progress_ms": 198000, "duration_ms": 200000, "artist_uri": "spotify:artist:dp",
            "artist": "Daft Punk", "source_label": "Spotify"}
    np._prev = last
    api.calls.clear()
    np._autoplay(None)                                  # fin du dernier titre : ça enchaîne sur l'artiste
    assert [c for c in api.calls if c[1] == "/v1/me/player/play"][-1][3] == {"context_uri": "spotify:artist:dp"}
    sp.pause()                                          # « coupe la musique » : plus rien ne relance
    np._prev = last
    api.calls.clear()
    np._autoplay(None)
    assert not [c for c in api.calls if c[1] == "/v1/me/player/play"]
    np._prev = {**last, "progress_ms": 20000}           # arrêt en plein morceau : pause voulue
    sp.user_paused = False
    np._autoplay(None)
    assert not [c for c in api.calls if c[1] == "/v1/me/player/play"]


def test_playlist_heard_without_verb(sv):
    from firmin.core import fastpath
    api = FakeSpotifyApi()
    api.active = True
    _sp(sv, api)
    reg = ToolRegistry(sv.permissions, sv.audit)
    spotify.register(reg)
    sv.tools = reg
    sv.settings.data["assistant"]["fast_answers"] = True
    _reply, call = fastpath.answer("Même à playlist chill.", ToolContext(sv))   # « mets ma » entendu « même à »
    assert call["name"] == "spotify" and call["args"]["query"] == "ma playlist chill"
    _reply, call = fastpath.answer("Mais ma playlist chill.", ToolContext(sv))
    assert call["name"] == "spotify" and call["args"] == {"action": "play", "query": "ma playlist chill"}


def test_dead_speaker_falls_back(sv):
    api = FakeSpotifyApi()
    api.devices = [{"id": "pc1", "name": "Web Player (Chrome)", "is_active": True, "volume_percent": 40},
                   {"id": "echo", "name": "Firmin bureau", "type": "Speaker", "is_active": False,
                    "volume_percent": 50}]
    api.dead = {"echo"}
    sv.settings.data.setdefault("spotify", {})["device"] = "Firmin bureau"
    sp = _sp(sv, api)
    sp.play_query("Daft Punk")
    assert api.on == "pc1" and "ne répond pas" in sp.note
    assert any(c[1] == "/v1/me/player" and c[0] == "PUT" for c in api.calls)    # réveil tenté


def test_playlist_names_heard_badly():
    from firmin.core.fastpath import PLAYLIST_ANY, _match_playlist as m, fix_playlist_word
    pls = [{"name": n} for n in ["CHΛLET", "Mix", "Jazz", "Running ", "Rock"]]
    for heard in ("mixe", "mixte", "Mick", "mic", "mixes", "MIX"):
        assert m(heard, pls)["name"] == "Mix", heard
    assert m("travail", pls) is None and m("travaille", pls) is None      # jamais CHΛLET par défaut
    assert m("challet", pls)["name"] == "CHΛLET"
    for said in ("Même appelé liste mix.", "Je vous l'appelé liste mix sur Spotify.", "Mets la play liste mix"):
        assert PLAYLIST_ANY.search(fix_playlist_word(said)).group("pl").strip() == "mix", said


def test_429_stops_all_requests_until_retry_after_and_opens_the_app(sv, monkeypatch):
    """« 429 QUOTA_EXCEEDED » (Retry-After ~7 h) → plus aucune requête envoyée, message clair, et la playlist
    connue s'ouvre quand même dans l'appli Spotify."""
    api = FakeSpotifyApi()
    sp = _sp(sv, api)
    assert sp.playlists()                                  # liste connue, gardée sur disque
    limited = {"on": True}

    def handler(req):
        if limited["on"] and "/v1/" in req.url.path:
            api.calls.append((req.method, req.url.path, {}, None))
            return httpx.Response(429, headers={"retry-after": "25000"},
                                  json={"error": {"status": 429, "reason": "QUOTA_EXCEEDED"}})
        return api(req)
    sp2 = _sp(sv, handler)
    sp2._cache = (0.0, [])
    opened = []
    monkeypatch.setattr(spotify, "open_in_app", lambda uri: opened.append(uri) or True)
    reg = ToolRegistry(sv.permissions, sv.audit)
    spotify.register(reg)
    api.calls.clear()
    res = reg.execute("spotify", {"action": "play", "query": "ma playlist chill"}, ToolContext(sv))
    assert res.ok and opened == ["spotify:playlist:p1"] and "appuyez sur lecture" in res.output["message"]
    n = len(api.calls)
    assert n <= 2
    res = reg.execute("spotify", {"action": "play", "query": "Daft Punk"}, ToolContext(sv))
    assert res.ok and opened[-1] == "spotify:search:Daft%20Punk"   # inconnue : recherche ouverte dans l'appli
    assert sp2.current() is None
    assert len(api.calls) == n                             # rien n'est envoyé pendant le blocage
    assert spotify.Spotify(sv.settings).blocked_for > 20000   # retenu après un redémarrage


def test_nowplaying_asks_spotify_rarely_when_nothing_plays(sv, monkeypatch):
    calls = []
    fake = type("S", (), {"connected": True, "current": lambda self: calls.append(1)})()
    np = nowplaying.NowPlaying(sv)
    monkeypatch.setattr(np, "_spotify", lambda: fake)
    for _ in range(10):                                    # 30 s de boucle à 3 s
        np.current()
    assert len(calls) == 1
