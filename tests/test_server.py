import re
import pytest
from fastapi.testclient import TestClient

from firmin.server.app import create_app
from tests.conftest import tool_call


@pytest.fixture
def client(sv):
    app = create_app(sv)
    c = TestClient(app)
    c.headers["X-Firmin-Token"] = app.state.token
    return c


def test_index_and_token_injected(client):
    r = client.get("/")
    assert r.status_code == 200 and "__FIRMIN_TOKEN__" not in r.text and "Firmin" in r.text
    assert client.get("/static/app.js").status_code == 200


def test_csrf_and_host_protection(client, sv):
    r = client.post("/api/emergency/stop", headers={"X-Firmin-Token": "faux"})
    assert r.status_code == 403 and not sv.killswitch.engaged
    r = client.get("/api/status", headers={"host": "evil.example.com"})
    assert r.status_code == 403


def test_chat_and_history(client):
    r = client.post("/api/chat", json={"message": "Bonjour"}).json()
    assert r["reply"] == "Bien, Monsieur."
    convs = client.get("/api/conversations").json()
    assert convs[0]["id"] == r["conversation_id"]
    detail = client.get(f"/api/conversations/{r['conversation_id']}").json()
    assert len(detail["messages"]) == 2
    assert client.get("/api/search/messages", params={"q": "Bonjour"}).json()
    assert client.delete(f"/api/conversations/{r['conversation_id']}").json()["deleted"]


def test_projects_tasks_goals(client):
    p = client.post("/api/projects", json={"name": "Boutique", "description": "test"}).json()
    client.post("/api/projects/active", json={"project_id": p["id"]})
    assert client.get("/api/status").json()["active_project_id"] == p["id"]
    t = client.post("/api/tasks", json={"title": "Étude", "project_id": p["id"]}).json()
    client.patch(f"/api/tasks/{t['id']}", json={"status": "done"})
    g = client.post("/api/goals", json={"title": "Lancer", "project_id": p["id"]}).json()
    client.patch(f"/api/goals/{g['id']}", json={"progress": 40})
    s = client.get(f"/api/projects/{p['id']}").json()
    assert s["tasks"] == [] and s["goals"][0]["progress"] == 40
    assert client.patch(f"/api/tasks/{t['id']}", json={"status": "zzz"}).status_code == 400


def test_memory_api(client):
    m = client.post("/api/memories", json={"content": "Préférence : thé vert", "kind": "preference"}).json()
    assert client.get("/api/memories", params={"q": "thé"}).json()[0]["id"] == m["id"]
    client.patch(f"/api/memories/{m['id']}", json={"status": "obsolete"})
    assert client.get("/api/memories").json() == []
    assert client.get("/api/memories", params={"include_obsolete": True}).json()[0]["status"] == "obsolete"
    assert client.delete(f"/api/memories/{m['id']}").json()["deleted"]
    assert client.post("/api/memories", json={"content": "x", "kind": "mauvais"}).status_code == 400


def test_approval_via_ui_executes(client, sv, fake_ollama, launched):
    fake_ollama.handler = lambda m, msgs, t, f: ({"content": "", "tool_calls": [tool_call("open_app", name="regedit")]}
                                                 if msgs[-1]["role"] == "user" else {"content": ""})
    client.post("/api/chat", json={"message": "ouvre regedit"})
    pending = client.get("/api/approvals").json()
    assert len(pending) == 1
    r = client.post(f"/api/approvals/{pending[0]['id']}", json={"approve": True}).json()
    assert r["result"]["ok"] and launched == ["regedit"]
    assert client.post(f"/api/approvals/{pending[0]['id']}", json={"approve": True}).status_code == 400


def test_emergency_endpoints(client, sv):
    client.post("/api/emergency/stop", json={})
    assert client.get("/api/status").json()["emergency"]["engaged"]
    assert client.post("/api/chat", json={"message": "fais quelque chose"}).json()["reply"].startswith("Arrêt d'urgence")
    client.post("/api/emergency/release")
    assert not sv.killswitch.engaged


def test_missions_api(client, sv, fake_ollama):
    m = client.post("/api/missions", json={"objective": "Analyse"}).json()
    assert client.get(f"/api/missions/{m['id']}").json()["status"] == "pending"
    assert client.post(f"/api/missions/{m['id']}/pause").json()["status"] == "paused"
    assert client.post(f"/api/missions/{m['id']}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/api/missions/{m['id']}/explode").status_code == 400


def test_settings_whitelist(client, sv):
    assert client.patch("/api/settings", json={"llm.chat_model": "qwen3:8b"}).status_code == 200
    assert sv.settings.get("llm.chat_model") == "qwen3:8b"
    assert client.patch("/api/settings", json={"security.allowed_roots": ["C:/"]}).status_code == 400
    assert client.patch("/api/settings", json={"server.host": "0.0.0.0"}).status_code == 400


def test_health_models_tools_audit(client):
    h = client.get("/api/health").json()
    assert h["ollama"]["ok"] and h["models"]["chat"]
    m = client.get("/api/models").json()
    assert m["recommendation"]["tier"] == "cpu-16"
    assert any(t["name"] == "run_command" for t in client.get("/api/tools").json())
    client.post("/api/chat", json={"message": "Bonjour"})
    assert isinstance(client.get("/api/audit").json(), list)


def test_voice_endpoints_without_voice(client):
    assert client.post("/api/voice/listen").status_code == 409


def test_websocket_events(client, sv):
    token = client.headers["X-Firmin-Token"]
    with client.websocket_connect(f"/ws?token={token}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"
        sv.events.set_state("thinking", "test")
        evt = ws.receive_json()
        assert evt["type"] == "state" and evt["state"] == "thinking"


def test_hud_page_served_with_token(client):
    r = client.get("/hud")
    assert r.status_code == 200 and "__FIRMIN_TOKEN__" not in r.text and "hud.js" in r.text
    assert client.get("/static/hud.js").status_code == 200
    assert re.search(r'src="/static/hud\.js\?v=\d+"', r.text)          # jamais l'ancien script après un git pull
    assert r.headers["cache-control"] == "no-store"


def test_hud_subsystems_needs_token_and_lists_domains(client, sv):
    assert client.get("/api/hud/subsystems", headers={"X-Firmin-Token": "faux"}).status_code == 403
    tok = client.app.state.token
    sv.store.add_memory("Camille paie le 5 du mois")
    r = client.get("/api/hud/subsystems", headers={"X-Firmin-Token": tok})
    assert r.status_code == 200 and "MUSIQUE" in r.json()
    groups = r.json()["MÉMOIRE"]
    assert groups[0]["name"] == "Faits" and any("Camille" in m for m in groups[0]["items"])


def test_spoofed_host_from_the_network_is_refused(sv):
    """Écoute ouverte aux satellites : un appareil du réseau local ne doit pas atteindre l'interface, même en
    prétendant s'appeler « 127.0.0.1 »."""
    remote = TestClient(create_app(sv), base_url="http://127.0.0.1", client=("192.168.1.50", 50000))
    assert remote.get("/").status_code == 403 and remote.get("/api/settings").status_code == 403


def test_spotify_callback_escapes_error(client):
    r = client.get("/spotify/callback", params={"error": "<script>alert(1)</script>"})
    assert r.status_code == 400 and "<script>" not in r.text
