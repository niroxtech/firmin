import json
from pathlib import Path

from firmin.core.services import Services
from firmin.config import load_settings
from tests.conftest import FakeOllama, tool_call


def mission_handler(plan_steps, step_behaviour=None):
    """Planifie `plan_steps` puis exécute chaque étape (par défaut : réponse texte directe)."""
    def handler(model, messages, tools, fmt):
        if fmt is not None:  # planification
            return {"content": json.dumps({"title": "Étude", "steps": [{"description": d} for d in plan_steps]})}
        first = messages[0]["content"]
        if first.startswith("Rédige le compte rendu"):
            return {"content": "## Synthèse\nTout est prêt."}
        if step_behaviour:
            r = step_behaviour(messages, tools)
            if r is not None:
                return r
        return {"content": "RÉSULTAT : étape faite."}
    return handler


def test_mission_end_to_end(sv, fake_ollama):
    fake_ollama.handler = mission_handler(["Rechercher", "Analyser", "Synthétiser"])
    p = sv.store.create_project("Marché")
    m = sv.missions.create("Analyse le marché", project_id=p["id"])
    sv.missions.run_until_idle()
    m = sv.missions.get(m["id"], with_steps=True)
    assert m["status"] == "done" and len(m["steps"]) == 3
    assert all(s["status"] == "done" for s in m["steps"])
    assert "Rapport enregistré" in m["result"]
    report = Path(m["result"].split("Rapport enregistré : ")[1].strip("_ \n"))
    assert report.exists() and "Marché" in str(report.parent)
    assert sv.store.list_memories(project_id=p["id"], scope="project")[0]["source"] == "mission"
    assert "open_app" not in fake_ollama.calls[1]["tools"]


def test_mission_tool_use_and_sources(sv, fake_ollama):
    import httpx
    from firmin.tools.web import WebClient
    sv.web = WebClient(sv.settings, transport=httpx.MockTransport(lambda r: httpx.Response(
        200, text='<a class="result__a" href="https://src.fr/a">A</a><div class="result__snippet">s</div>')))

    def step(messages, tools):
        if messages[-1]["role"] == "user":
            return {"content": "", "tool_calls": [tool_call("web_search", query="styling")]}
        return {"content": "RÉSULTAT : une source trouvée."}
    fake_ollama.handler = mission_handler(["Chercher"], step)
    m = sv.missions.create("Cherche")
    sv.missions.run_until_idle()
    s = sv.missions.get(m["id"], with_steps=True)["steps"][0]
    assert s["status"] == "done" and "https://src.fr/a" in s["output"]


def test_mission_waits_for_approval_then_resumes(sv, fake_ollama, docs):
    target = docs / "synthese.md"

    def step(messages, tools):
        if messages[-1]["role"] == "user":
            return {"content": "", "tool_calls": [tool_call("write_file", path=str(target), content="Synthèse")]}
        if messages[-1]["role"] == "tool":
            return {"content": "RÉSULTAT : " + messages[-1]["content"][:60]}
    fake_ollama.handler = mission_handler(["Écrire la synthèse"], step)
    m = sv.missions.create("Écris")
    sv.missions.run_until_idle()
    assert sv.missions.get(m["id"])["status"] == "waiting_approval" and not target.exists()
    ap = sv.permissions.pending()[0]
    assert ap["mission_id"] == m["id"]
    sv.permissions.resolve(ap["id"], True, "user", "ui")
    sv.missions.run_until_idle()
    assert target.read_text(encoding="utf-8") == "Synthèse"
    assert sv.missions.get(m["id"])["status"] == "done"


def test_mission_denied_action_continues(sv, fake_ollama, docs):
    def step(messages, tools):
        if messages[-1]["role"] == "user":
            return {"content": "", "tool_calls": [tool_call("write_file", path=str(docs / "x.md"), content="x")]}
        return {"content": "RÉSULTAT : action refusée, contournement impossible."}
    fake_ollama.handler = mission_handler(["Écrire"], step)
    m = sv.missions.create("Écris")
    sv.missions.run_until_idle()
    sv.permissions.resolve(sv.permissions.pending()[0]["id"], False, "user", "ui")
    sv.missions.run_until_idle()
    m = sv.missions.get(m["id"], with_steps=True)
    assert m["status"] == "done" and not (docs / "x.md").exists() and "refusée" in m["steps"][0]["output"]


def test_mission_retry_then_fail_step(sv, fake_ollama, monkeypatch):
    monkeypatch.setattr("firmin.missions.manager.time.sleep", lambda s: None)
    attempts = {"n": 0}

    def step(messages, tools):
        attempts["n"] += 1
        raise RuntimeError("panne transitoire")
    fake_ollama.handler = mission_handler(["Fragile", "Solide"], None)
    orig = fake_ollama.handler

    def handler(model, messages, tools, fmt):
        if fmt is None and "Fragile" in messages[0]["content"] and "Étape 1/2" in messages[0]["content"]:
            return step(messages, tools)
        return orig(model, messages, tools, fmt)
    fake_ollama.handler = handler
    m = sv.missions.create("Test")
    sv.missions.run_until_idle()
    m = sv.missions.get(m["id"], with_steps=True)
    assert attempts["n"] == 2                                   # 1 essai + 1 reprise (max_retries=1)
    assert [s["status"] for s in m["steps"]] == ["failed", "done"]
    assert m["status"] == "done" and "1 étape(s) en échec" in m["result"]


def test_recovery_after_crash(home, fake_ollama):
    fake_ollama.handler = mission_handler(["A", "B"])
    hw = {"ram_gb": 16, "gpus": [], "disk_free_gb": 200}
    sv1 = Services(load_settings(home), ollama=fake_ollama, hardware=hw, launcher=lambda x: None)
    m = sv1.missions.create("Reprise")
    sv1.missions.tick()                                         # planification
    sv1.db.execute("UPDATE mission_steps SET status='running' WHERE idx=1")  # crash en pleine étape
    sv1.db.close()
    sv2 = Services(load_settings(home), ollama=fake_ollama, hardware=hw, launcher=lambda x: None)
    assert sv2.missions.recover() == 1
    sv2.missions.run_until_idle()
    assert sv2.missions.get(m["id"])["status"] == "done"
    sv2.close()


def test_emergency_stop_pauses_missions(sv, fake_ollama):
    fake_ollama.handler = mission_handler(["A", "B"])
    m = sv.missions.create("Urgence")
    sv.missions.tick()
    sv.killswitch.engage("test")
    assert sv.missions.get(m["id"])["status"] == "paused"
    assert sv.missions.tick() is False
    sv.killswitch.release()
    assert sv.missions.tick() is False                          # reste en pause : reprise manuelle requise
    sv.missions.resume(m["id"])
    sv.missions.run_until_idle()
    assert sv.missions.get(m["id"])["status"] == "done"
    assert any(a["action"] == "emergency_stop" for a in sv.audit.recent())


def test_cancel_and_planning_failure(sv, fake_ollama):
    fake_ollama.handler = lambda m, msgs, t, f: {"content": "pas du json"}
    m = sv.missions.create("Plan impossible")
    sv.missions.run_until_idle()
    assert sv.missions.get(m["id"])["status"] == "failed"
    m2 = sv.missions.create("À annuler")
    assert sv.missions.cancel(m2["id"])["status"] == "cancelled"
    assert sv.missions.tick() is False


def test_background_worker(sv, fake_ollama):
    import time
    fake_ollama.handler = mission_handler(["A"])
    sv.missions.start_worker()
    m = sv.missions.create("Arrière-plan")
    end = time.time() + 5
    while time.time() < end and sv.missions.get(m["id"])["status"] != "done":
        time.sleep(0.05)
    assert sv.missions.get(m["id"])["status"] == "done"


def test_paused_while_waiting_approval_is_not_skipped(sv, fake_ollama, docs):
    target = docs / "synthese.md"

    def step(messages, tools):
        if messages[-1]["role"] == "user" and "synthèse" in messages[-1]["content"]:
            return {"content": "", "tool_calls": [tool_call("write_file", path=str(target), content="Synthèse")]}
    fake_ollama.handler = mission_handler(["Écrire la synthèse", "Relire"], step)
    m = sv.missions.create("Écris")
    sv.missions.run_until_idle()
    sv.missions.pause(m["id"])
    sv.missions.resume(m["id"])
    sv.missions.run_until_idle()
    assert sv.missions.get(m["id"])["status"] == "waiting_approval"
    sv.permissions.resolve(sv.permissions.pending()[0]["id"], True, "user", "ui")
    sv.missions.run_until_idle()
    assert target.exists() and sv.missions.get(m["id"])["status"] == "done"


def test_cancelled_while_planning_stays_cancelled(sv, fake_ollama):
    plan = mission_handler(["Étape"])
    m = sv.missions.create("À annuler en route")

    def handler(*a):
        sv.missions.cancel(m["id"])
        return plan(*a)
    fake_ollama.handler = handler
    sv.missions.run_until_idle()
    assert sv.missions.get(m["id"])["status"] == "cancelled"
