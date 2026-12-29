"""Satellites réseau : un micro + une enceinte dans une autre pièce, reliés à Firmin par WebSocket."""
import json
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from firmin.satellite.hub import float_to_pcm16, pcm16_to_float
from firmin.server.app import create_app
from tests.test_voice import FakeSTT, FakeTTS, SR, silence, speech


@pytest.fixture
def sat_client(sv, fake_ollama):
    sv.settings.data["satellites"] = {"enabled": True, "tokens": {"salon": "jeton-salon"}}
    stt = FakeSTT(["Firmin, quelle heure est-il ?"])
    tts = FakeTTS()
    sv.voice_engine_factory = lambda: (stt, tts)
    fake_ollama.handler = lambda *a: {"content": "Il est vingt heures."}
    return TestClient(create_app(sv)), stt, tts


def test_pcm_roundtrip():
    x = np.linspace(-1, 1, 100).astype(np.float32)
    assert np.allclose(pcm16_to_float(float_to_pcm16(x)), x, atol=1e-4)


def test_bad_token_rejected(sat_client, sv):
    client, _, _ = sat_client
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/satellite?token=faux") as ws:
            ws.receive_text()
    assert sv.audit.recent(5)[0]["outcome"] == "blocked"


def test_disabled_by_default(sv):
    client = TestClient(create_app(sv))
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/satellite?token=x") as ws:
            ws.receive_text()


def test_satellite_full_turn(sat_client, sv):
    client, stt, tts = sat_client
    with client.websocket_connect("/ws/satellite?token=jeton-salon") as ws:
        assert json.loads(ws.receive_text())["type"] == "welcome"
        ws.send_text(json.dumps({"type": "hello", "name": "salon", "sample_rate": SR}))
        audio = np.concatenate(silence(600) + speech(900) + silence(900))
        for i in range(0, audio.size, 1600):
            ws.send_bytes(float_to_pcm16(audio[i:i + 1600]))
        got_audio = None
        deadline = time.time() + 10
        while time.time() < deadline:
            msg = ws.receive()
            if msg.get("text"):
                data = json.loads(msg["text"])
                if data["type"] == "audio":
                    pcm = ws.receive_bytes()
                    ws.send_text(json.dumps({"type": "playback_done", "id": data["id"]}))
                    if len(pcm) == 1600 * 2:             # FakeTTS : 1600 échantillons (le « ding » est ignoré)
                        got_audio = data
                        break
        assert got_audio and got_audio["rate"] == 16000
        assert tts.spoken == ["Il est vingt heures."]
        assert any(s["name"] == "salon" for s in sv.satellites.status())
        conv = sv.store.list_conversations()[0]
        assert sv.store.get_messages(conv["id"])[0]["content"] == "quelle heure est-il ?"
    time.sleep(0.2)
    assert sv.satellites.status() == []                    # session libérée à la déconnexion


def test_reference_client_against_real_server(sv, fake_ollama, monkeypatch):
    """Client satellite de référence ↔ vrai serveur uvicorn (micro et enceinte simulés)."""
    import socket
    import threading
    import uvicorn
    from firmin.satellite import client as client_mod
    from firmin.voice import audio as audio_mod

    sv.settings.data["satellites"] = {"enabled": True, "tokens": {"bureau": "jeton-bureau"}}
    stt, tts = FakeSTT(["Firmin, bonjour"]), FakeTTS()
    sv.voice_engine_factory = lambda: (stt, tts)
    fake_ollama.handler = lambda *a: {"content": "Bonjour Monsieur."}
    played = []

    class FakeMic:
        def __init__(self, *a, **k):
            self.frame_time = time.monotonic()

        def open(self):
            pass

        def frames(self):
            for f in silence(600) + speech(900) + silence(3000):
                self.frame_time = time.monotonic()
                time.sleep(0.002)
                yield f

        def close(self):
            pass

    class FakeSpeaker:
        def __init__(self, device, preroll_ms=0, reference_sink=None, ref_rate=16000):
            self.sink = reference_sink

        def play(self, audio, rate, stop):
            played.append((rate, audio.size))
            if self.sink:
                self.sink(audio, time.monotonic())
            return True

    monkeypatch.setattr(audio_mod, "MicSource", FakeMic)
    monkeypatch.setattr(audio_mod, "SpeakerOutput", FakeSpeaker)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(create_app(sv), host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    deadline = time.time() + 5
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    cl = client_mod.SatelliteClient(f"ws://127.0.0.1:{port}", "jeton-bureau", "bureau")
    threading.Thread(target=cl.run, daemon=True).start()
    deadline = time.time() + 10
    while not played and time.time() < deadline:
        time.sleep(0.05)
    cl.close()
    server.should_exit = True
    th.join(timeout=5)
    assert played and played[0][0] == 16000
    assert tts.spoken == ["Bonjour Monsieur."]
